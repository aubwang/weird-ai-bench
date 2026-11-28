"""Blind human audit and checker-notes ablation tool for paired studies.

Subcommands:
  select  Pick a near-disjoint (balanced) or high-checker-delta (top-delta) pair manifest.
  rate    Interactive blind CLI rater (shuffled order, no model names or check notes).
  ablate  Dry-run (default) or run (--run) a no-check-notes judge ablation on the manifest.
  report  Compare blind human votes and/or no-check-notes ablation against baseline verdicts.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
from pathlib import Path
import random
import sys
import threading
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from weird_ai_bench.judge import JUDGE_VERSION, pair_models, pairwise  # noqa: E402
from weird_ai_bench.leaderboard import (  # noqa: E402
    _judge_input_hash, _score as rec_score, load_runs, pair_key,
)
from weird_ai_bench.llm import DEFAULT_MAX_TOKENS, OpenRouterClient  # noqa: E402
from weird_ai_bench.orchestrate import render_sheet, result_scenario  # noqa: E402
from weird_ai_bench.spec import result_spec  # noqa: E402


def checker_flag_count(run: dict) -> int:
    """Count automated check failure flags shown in check_notes (excludes guessed-pronunciation notes)."""
    spec = result_spec(run)
    verification = run.get("verification") or {}
    flags = 0
    for key in dict.fromkeys(spec.performance_order):
        part = run["parts"].get(key) or {}
        if key not in verification or part.get("author") in ("fixed", "original"):
            continue
        rep, sec = verification[key], spec.sections[key]
        lines = rep.get("lines", [])
        for line in lines:
            if not line.get("syllables_ok"):
                flags += 1
            else:
                flags += len(line.get("stress_issues", []))
                if line.get("split_ok") is False:
                    flags += 1
            if line.get("copied"):
                flags += 1
        missing = len(sec.lines) - len(lines)
        if missing > 0:
            flags += missing
        flags += sum(1 for e in rep.get("structure_errors", [])
                     if not (missing > 0 and "needs exactly" in e))
        flags += len(rep.get("rhyme_errors", []))
    return flags


def _load_study_song(study: Path, slug: str, judging: str = "judging") -> tuple[dict, dict[str, dict]]:
    folder = study / judging / slug
    lb = json.loads((folder / "leaderboard.json").read_text(encoding="utf-8"))
    runs = {r["id"]: r for r in load_runs([str(folder)])}
    return lb, runs


def _baseline_settings(lb: dict) -> tuple[bool, tuple]:
    an = lb.get("analysis") or {}
    verbatim = bool(an.get("held_out_panel", False))
    settings = (an.get("judge_temperature"), an.get("judge_effort"), an.get("judge_seed"))
    return verbatim, settings


def _norm_settings(temperature, effort, seed) -> tuple:
    return (temperature, effort, seed)


def _ablation_cache_key(judge: str, a_id: str, b_id: str, a_hash: str, b_hash: str,
                        settings: tuple) -> tuple:
    x, y = sorted(((a_id, a_hash), (b_id, b_hash)))
    return (judge, JUDGE_VERSION, False, x, y, settings)


def _valid_ablation_row(row: dict) -> bool:
    return (isinstance(row, dict)
            and row.get("status") != "unresolved"
            and row.get("include_check_notes") is False
            and row.get("judge_version") == JUDGE_VERSION
            and isinstance(row.get("a_input_sha256"), str)
            and isinstance(row.get("b_input_sha256"), str))


def select_pairs(study: Path, per_song: int = 20, mode: str = "balanced",
                 max_song_reuse: int = 2, seed: int = 0, judging: str = "judging") -> dict:
    """Select pairs from a finished study without looking at judge verdicts."""
    if mode not in ("balanced", "top-delta"):
        raise ValueError("mode must be 'balanced' or 'top-delta'")
    if max_song_reuse < 1:
        raise ValueError("max_song_reuse must be at least 1")
    plan = json.loads((study / "plan.json").read_text(encoding="utf-8"))
    rng = random.Random(seed)
    items = []
    for slug in plan["songs"]:
        lb, runs = _load_study_song(study, slug, judging)
        schedule = [tuple(p) for p in lb["schedule"] if p[0] in runs and p[1] in runs]
        flags = {rid: checker_flag_count(run) for rid, run in runs.items()}
        models = {rid: run["config"]["models"][0] for rid, run in runs.items()}
        title = next(iter(runs.values()))["spec_snapshot"]["title"] if runs else slug
        song_use: Counter[str] = Counter()
        model_use: Counter[str] = Counter()
        pool = list(schedule)
        rng.shuffle(pool)
        chosen: list[tuple[str, str]] = []
        while pool and len(chosen) < per_song:
            if mode == "balanced":
                best = min(
                    pool,
                    key=lambda p: (
                        max(song_use[p[0]], song_use[p[1]]),
                        song_use[p[0]] + song_use[p[1]],
                        model_use[models[p[0]]] + model_use[models[p[1]]],
                    ),
                )
            else:
                eligible = [p for p in pool
                            if song_use[p[0]] < max_song_reuse and song_use[p[1]] < max_song_reuse]
                if not eligible:
                    break  # Never silently violate --max-song-reuse.
                best = min(
                    eligible,
                    key=lambda p: (
                        -abs(flags[p[0]] - flags[p[1]]),
                        max(song_use[p[0]], song_use[p[1]]),
                        song_use[p[0]] + song_use[p[1]],
                    ),
                )
            pool.remove(best)
            chosen.append(best)
            song_use[best[0]] += 1
            song_use[best[1]] += 1
            model_use[models[best[0]]] += 1
            model_use[models[best[1]]] += 1
        for a_id, b_id in chosen:
            order = [a_id, b_id] if rng.random() < 0.5 else [b_id, a_id]
            items.append({
                "pair_id": f"{slug}:{pair_key(a_id, b_id)}",
                "song": slug,
                "song_title": title,
                "display_order": order,
                "checker_flags": {order[0]: flags[order[0]], order[1]: flags[order[1]]},
                "checker_delta": abs(flags[order[0]] - flags[order[1]]),
            })
    rng.shuffle(items)
    return {
        "version": 1,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "study": str(study.resolve()),
        "judging": judging,
        "mode": mode,
        "per_song": per_song,
        "max_song_reuse": max_song_reuse if mode == "top-delta" else None,
        "seed": seed,
        "items": items,
    }


def _sign(score: float) -> int:
    return 1 if score > 0.5 else -1 if score < 0.5 else 0


def exact_two_sided_sign_p(k: int, m: int) -> float | None:
    """Exact two-sided binomial sign-test p-value for a k-vs-m split."""
    n = k + m
    if n == 0:
        return None
    tail = sum(math.comb(n, i) for i in range(max(k, m), n + 1)) / (2 ** n)
    return min(1.0, 2.0 * tail)


def _baseline_scores(study: Path, slug: str, judging: str) -> tuple[dict, dict[tuple[str, str], dict]]:
    """Return (leaderboard, map (judge, pair_key) -> baseline record with canonical score)."""
    lb, _ = _load_study_song(study, slug, judging)
    out = {}
    for rec in lb["records"]:
        if rec.get("status") == "unresolved" or rec.get("judge") == "forfeit":
            continue
        pkey = pair_key(rec["a"], rec["b"])
        first_id = pkey.split("|", 1)[0]
        score = float(rec_score(rec)) if rec["a"] == first_id else 1.0 - float(rec_score(rec))
        out[(rec["judge"], pkey)] = {
            "score": score,
            "consistent": bool(rec.get("consistent")),
            "known_cost": rec.get("known_cost"),
        }
    return lb, out


def _retest_noise_by_judge(study: Path, slugs: list[str], judging: str,
                           baseline: str = "judging-first-pass") -> dict[str, tuple[int, int]]:
    stats: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for slug in slugs:
        p1 = study / baseline / slug / "judgments.jsonl"
        p2 = study / judging / slug / "judgments.jsonl"
        if not (p1.exists() and p2.exists()) or p1.resolve() == p2.resolve():
            continue

        def load_cache(path: Path) -> dict[tuple, tuple[float, object]]:
            rows = {}
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                if r.get("status") == "unresolved" or not r.get("a_input_sha256"):
                    continue
                x, y = sorted(((r["a"], r["a_input_sha256"]), (r["b"], r["b_input_sha256"])))
                score = float(rec_score(r)) if r["a"] == x[0] else 1.0 - float(rec_score(r))
                rows[(r["judge"], r.get("judge_version"), x, y)] = (score, r.get("responses"))
            return rows

        first, second = load_cache(p1), load_cache(p2)
        for key, (s1, resp1) in first.items():
            if key in second:
                s2, resp2 = second[key]
                if resp1 and resp1 == resp2:
                    continue
                stats[key[0]][1] += 1
                if abs(s1 - s2) > 1e-9:
                    stats[key[0]][0] += 1
    return {j: (v[0], v[1]) for j, v in sorted(stats.items())}


def _estimate_ablation_cost(study: Path, items: list[dict], judge: str, judging: str) -> tuple[float | None, int]:
    costs = []
    for slug in sorted({it["song"] for it in items}):
        lb, _ = _load_study_song(study, slug, judging)
        for rec in lb["records"]:
            if rec.get("judge") == judge and rec.get("known_cost") is not None:
                costs.append(float(rec["known_cost"]))
    if not costs:
        return None, len(items) * 2
    per_pair = sum(costs) / len(costs)
    return per_pair * len(items), len(items) * 2


def cmd_select(args) -> int:
    manifest = select_pairs(
        args.study, per_song=args.per_song, mode=args.mode,
        max_song_reuse=args.max_song_reuse, seed=args.seed, judging=args.judging,
    )
    out = args.out or (args.study / f"audit-{args.mode}-{args.per_song}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    by_song = Counter(it["song"] for it in manifest["items"])
    max_reuse = max(Counter(rid for it in manifest["items"] for rid in it["display_order"]).values(), default=0)
    mean_delta = (sum(it["checker_delta"] for it in manifest["items"]) / len(manifest["items"])
                  if manifest["items"] else 0.0)
    print(f"Wrote {out}: {len(manifest['items'])} pairs ({dict(by_song)}), "
          f"mode={args.mode}, max song reuse={max_reuse}, mean checker-flag delta={mean_delta:.2f}")
    return 0


def cmd_rate(args) -> int:
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    study = Path(manifest["study"])
    judging = manifest.get("judging", "judging")
    out = args.out or args.manifest.with_name(f"{args.manifest.stem}.ratings.{args.rater}.jsonl")
    done: dict[str, dict] = {}
    familiarity: dict[str, str] = {}
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("type") == "familiarity":
                familiarity[row["song"]] = row["level"]
            elif "pair_id" in row:
                done[row["pair_id"]] = row

    runs_by_song: dict[str, dict[str, dict]] = {}
    for slug in sorted({it["song"] for it in manifest["items"]}):
        _, runs_by_song[slug] = _load_study_song(study, slug, judging)

    remaining = [it for it in manifest["items"] if it["pair_id"] not in done]
    print(f"Blind audit ({args.rater}): {len(done)}/{len(manifest['items'])} rated, {len(remaining)} remaining.")
    if not remaining:
        return 0

    with out.open("a", encoding="utf-8") as fh:
        for idx, item in enumerate(remaining, len(done) + 1):
            slug = item["song"]
            first_id, second_id = item["display_order"]
            r1, r2 = runs_by_song[slug][first_id], runs_by_song[slug][second_id]
            spec = result_spec(r1)
            if slug not in familiarity:
                while True:
                    ans = input(f"\nHow well do you know the tune of \"{spec.title}\" ({spec.artist})? "
                                "[high / some / none]: ").strip().lower()
                    if ans in ("high", "some", "none"):
                        familiarity[slug] = ans
                        fh.write(json.dumps({"type": "familiarity", "rater": args.rater,
                                             "song": slug, "level": ans}) + "\n")
                        fh.flush()
                        break
            setup = result_scenario(r1).render(spec)
            print("\n" + "=" * 72)
            print(f"Pair {idx}/{len(manifest['items'])} · \"{spec.title}\" ({spec.artist})")
            if setup:
                print(f"Setup: {setup}")
            print("\n--- SONG 1 ---")
            print(render_sheet(r1, blind=True, show_scores=False).strip())
            print("\n--- SONG 2 ---")
            print(render_sheet(r2, blind=True, show_scores=False).strip())
            print("-" * 72)
            viewed_ref = False
            while True:
                choice = input("Which works better as a comic parody of this song? "
                               "[1 / 2 / tie / ref / skip / quit]: ").strip().lower()
                if choice == "ref":
                    viewed_ref = True
                    print("\n--- REFERENCE LYRICS ---")
                    print(spec.reference_text() or "(none)")
                    print("-" * 72)
                    continue
                if choice == "quit":
                    return 0
                if choice in ("1", "2", "tie", "skip"):
                    break
            if choice == "skip":
                continue
            note = input("Optional one-line note (Enter to skip): ").strip()
            row = {
                "pair_id": item["pair_id"],
                "song": slug,
                "rater": args.rater,
                "display_order": [first_id, second_id],
                "choice": choice,
                "winner_id": first_id if choice == "1" else second_id if choice == "2" else "tie",
                "viewed_reference": viewed_ref,
                "note": note or None,
                "rated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            fh.write(json.dumps(row) + "\n")
            fh.flush()
    print(f"Saved blind ratings to {out}")
    return 0


_WEB_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Blind Parody Audit</title>
<style>
  :root {
    --bg: #0f1115; --card: #171a21; --card2: #1d212b; --border: #2a303c;
    --text: #e6e9ef; --muted: #94a0b8; --accent: #6ea8fe; --accent-bg: #1d2b44;
    --ok: #3fb950; --warn: #d29922;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.5;
  }
  header {
    position: sticky; top: 0; z-index: 10; background: rgba(15,17,21,0.94);
    backdrop-filter: blur(8px); border-bottom: 1px solid var(--border);
    padding: 12px 20px; display: flex; flex-wrap: wrap; align-items: center; gap: 14px;
  }
  .title { font-weight: 700; font-size: 16px; }
  .meta { color: var(--muted); font-size: 13px; }
  .progress-wrap { flex: 1; min-width: 140px; max-width: 260px; height: 8px; background: var(--card2); border-radius: 99px; overflow: hidden; }
  .progress-bar { height: 100%; background: var(--accent); transition: width 0.2s; }
  .pill-group { display: inline-flex; gap: 6px; align-items: center; font-size: 12px; color: var(--muted); }
  .pill {
    border: 1px solid var(--border); background: var(--card); color: var(--text);
    padding: 4px 10px; border-radius: 99px; cursor: pointer; font-size: 12px;
  }
  .pill.active { border-color: var(--accent); background: var(--accent-bg); color: #fff; }
  main { max-width: 1360px; margin: 0 auto; padding: 18px 20px 130px; }
  .setup {
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 12px 16px; margin-bottom: 14px; font-size: 14px; color: var(--muted);
  }
  .setup strong { color: var(--text); }
  .ref-box {
    display: none; background: #131720; border: 1px solid var(--border); border-radius: 10px;
    padding: 14px 18px; margin-bottom: 16px; white-space: pre-wrap; font-size: 13.5px; color: #c7d0e0;
    max-height: 360px; overflow-y: auto;
  }
  .ref-box.open { display: block; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; align-items: start; }
  @media (max-width: 860px) { .grid { grid-template-columns: 1fr; } }
  .song-card {
    background: var(--card); border: 1px solid var(--border); border-radius: 12px;
    padding: 16px 20px; transition: border-color 0.15s;
  }
  .song-card.picked { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
  .song-head {
    display: flex; justify-content: space-between; align-items: center;
    padding-bottom: 10px; margin-bottom: 12px; border-bottom: 1px solid var(--border);
    font-weight: 700; font-size: 15px; letter-spacing: 0.02em;
  }
  .sec-title {
    margin: 14px 0 4px; font-size: 12px; font-weight: 700; text-transform: uppercase;
    letter-spacing: 0.06em; color: var(--accent);
  }
  .sec-title:first-child { margin-top: 0; }
  .lyrics { white-space: pre-wrap; font-size: 14.5px; line-height: 1.55; }
  .dock {
    position: fixed; bottom: 0; left: 0; right: 0; z-index: 20;
    background: rgba(15,17,21,0.96); backdrop-filter: blur(10px);
    border-top: 1px solid var(--border); padding: 12px 20px;
  }
  .dock-inner {
    max-width: 1360px; margin: 0 auto; display: flex; flex-wrap: wrap;
    gap: 10px; align-items: center; justify-content: space-between;
  }
  .btn-group { display: flex; gap: 8px; flex-wrap: wrap; }
  button.act {
    border: 1px solid var(--border); background: var(--card2); color: var(--text);
    padding: 9px 16px; border-radius: 8px; font-size: 14px; font-weight: 600; cursor: pointer;
  }
  button.act:hover { border-color: var(--accent); }
  button.act.primary { background: var(--accent-bg); border-color: var(--accent); color: #fff; }
  button.act.subtle { font-weight: 500; color: var(--muted); }
  input.note {
    flex: 1; min-width: 220px; background: var(--card); border: 1px solid var(--border);
    color: var(--text); padding: 9px 12px; border-radius: 8px; font-size: 13.5px;
  }
  kbd {
    background: var(--bg); border: 1px solid var(--border); border-radius: 4px;
    padding: 1px 5px; font-size: 11px; color: var(--muted); margin-right: 6px;
  }
  .done-box {
    max-width: 560px; margin: 80px auto; text-align: center; background: var(--card);
    border: 1px solid var(--border); border-radius: 14px; padding: 32px;
  }
</style>
</head>
<body>
<header>
  <div class="title" id="hdr-title">Blind Parody Audit</div>
  <div class="meta" id="hdr-progress">Loading...</div>
  <div class="progress-wrap"><div class="progress-bar" id="hdr-bar" style="width:0%"></div></div>
  <div class="pill-group" id="fam-wrap" style="display:none">
    <span>Tune familiarity:</span>
    <button class="pill" data-fam="high">High</button>
    <button class="pill" data-fam="some">Some</button>
    <button class="pill" data-fam="none">None</button>
  </div>
  <button class="pill" id="btn-ref"><kbd>R</kbd>Reference lyrics</button>
</header>
<main id="app"></main>
<div class="dock" id="dock" style="display:none">
  <div class="dock-inner">
    <div class="btn-group">
      <button class="act primary" id="btn-1"><kbd>1</kbd>Song 1 is better</button>
      <button class="act" id="btn-tie"><kbd>T</kbd>Tie</button>
      <button class="act primary" id="btn-2"><kbd>2</kbd>Song 2 is better</button>
    </div>
    <input class="note" id="note" type="text" placeholder="Optional one-line note (saved with your pick)">
    <div class="btn-group">
      <button class="act subtle" id="btn-skip"><kbd>S</kbd>Skip</button>
    </div>
  </div>
</div>
<script>
let state = null;
let current = null;
let refOpen = false;
let refViewedThisPair = false;

function renderLyrics(sheet) {
  const parts = sheet.split(/\\n(?=## )/);
  return parts.map(block => {
    const lines = block.split('\\n');
    if (lines[0].startsWith('## ')) {
      const h = lines[0].slice(3);
      const body = lines.slice(1).join('\\n').replace(/  \\n/g, '\\n').trim();
      return `<div class="sec-title">${esc(h)}</div><div class="lyrics">${esc(body)}</div>`;
    }
    return `<div class="lyrics">${esc(block.trim())}</div>`;
  }).join('');
}

function esc(s) {
  return s.replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
}

async function loadState() {
  const res = await fetch('/api/state');
  state = await res.json();
  current = state.next_item;
  refViewedThisPair = refOpen;
  render();
}

function render() {
  const pct = state.total ? Math.round((state.done / state.total) * 100) : 100;
  document.getElementById('hdr-progress').textContent =
    `${state.rater} · ${state.done}/${state.total} rated (${pct}%)`;
  document.getElementById('hdr-bar').style.width = pct + '%';

  const app = document.getElementById('app');
  const dock = document.getElementById('dock');
  const famWrap = document.getElementById('fam-wrap');

  if (!current) {
    document.getElementById('hdr-title').textContent = 'Blind Parody Audit — Complete';
    famWrap.style.display = 'none';
    dock.style.display = 'none';
    app.innerHTML = `<div class="done-box">
      <h2>All ${state.total} pairs rated!</h2>
      <p class="meta">Saved to <code>${esc(state.out_path)}</code>.<br>You can close this tab and run <code>blind_audit.py report</code>.</p>
    </div>`;
    return;
  }

  document.getElementById('hdr-title').textContent =
    `Pair ${state.done + 1}/${state.total} · ${current.song_title} (${current.artist})`;
  famWrap.style.display = 'inline-flex';
  const fam = state.familiarity[current.song] || null;
  document.querySelectorAll('#fam-wrap .pill').forEach(b => {
    b.classList.toggle('active', b.dataset.fam === fam);
  });
  dock.style.display = 'block';
  document.getElementById('note').value = '';

  app.innerHTML = `
    ${current.setup ? `<div class="setup"><strong>Setup:</strong> ${esc(current.setup)}</div>` : ''}
    <div class="ref-box ${refOpen ? 'open' : ''}" id="ref-box">${esc(current.reference || '(no reference lyrics)')}</div>
    <div class="grid">
      <div class="song-card" id="card-1">
        <div class="song-head"><span>SONG 1</span></div>
        ${renderLyrics(current.song1)}
      </div>
      <div class="song-card" id="card-2">
        <div class="song-head"><span>SONG 2</span></div>
        ${renderLyrics(current.song2)}
      </div>
    </div>
  `;
  window.scrollTo({top: 0, behavior: 'instant'});
}

async function setFam(level) {
  if (!current) return;
  await fetch('/api/familiarity', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({song: current.song, level})
  });
  state.familiarity[current.song] = level;
  render();
}

async function submitVote(choice) {
  if (!current) return;
  const note = document.getElementById('note').value.trim();
  await fetch('/api/vote', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({pair_id: current.pair_id, choice, note: note || null, viewed_reference: refViewedThisPair})
  });
  await loadState();
}

document.querySelectorAll('#fam-wrap .pill').forEach(b => {
  b.addEventListener('click', () => setFam(b.dataset.fam));
});
document.getElementById('btn-ref').addEventListener('click', () => {
  refOpen = !refOpen;
  if (refOpen) refViewedThisPair = true;
  const box = document.getElementById('ref-box');
  if (box) box.classList.toggle('open', refOpen);
});
document.getElementById('btn-1').addEventListener('click', () => submitVote('1'));
document.getElementById('btn-2').addEventListener('click', () => submitVote('2'));
document.getElementById('btn-tie').addEventListener('click', () => submitVote('tie'));
document.getElementById('btn-skip').addEventListener('click', () => submitVote('skip'));

document.addEventListener('keydown', e => {
  if (document.activeElement && document.activeElement.tagName === 'INPUT') return;
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const k = e.key.toLowerCase();
  if (k === '1') submitVote('1');
  else if (k === '2') submitVote('2');
  else if (k === 't') submitVote('tie');
  else if (k === 's') submitVote('skip');
  else if (k === 'r') document.getElementById('btn-ref').click();
});

loadState();
</script>
</body>
</html>
"""


def cmd_web(args) -> int:
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    study = Path(manifest["study"])
    judging = manifest.get("judging", "judging")
    out = args.out or args.manifest.with_name(f"{args.manifest.stem}.ratings.{args.rater}.jsonl")
    done: dict[str, dict] = {}
    familiarity: dict[str, str] = {}
    skipped: set[str] = set()
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("type") == "familiarity":
                familiarity[row["song"]] = row["level"]
            elif "pair_id" in row:
                done[row["pair_id"]] = row

    runs_by_song: dict[str, dict[str, dict]] = {}
    for slug in sorted({it["song"] for it in manifest["items"]}):
        _, runs_by_song[slug] = _load_study_song(study, slug, judging)

    items_by_id = {it["pair_id"]: it for it in manifest["items"]}
    lock = threading.Lock()

    def build_next():
        for it in manifest["items"]:
            pid = it["pair_id"]
            if pid in done or pid in skipped:
                continue
            slug = it["song"]
            first_id, second_id = it["display_order"]
            r1, r2 = runs_by_song[slug][first_id], runs_by_song[slug][second_id]
            spec = result_spec(r1)
            return {
                "pair_id": pid,
                "song": slug,
                "song_title": spec.title,
                "artist": spec.artist,
                "setup": result_scenario(r1).render(spec),
                "reference": spec.reference_text() or "",
                "song1": render_sheet(r1, blind=True, show_scores=False),
                "song2": render_sheet(r2, blind=True, show_scores=False),
            }
        return None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            return

        def _send(self, code: int, body: bytes, content_type: str):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/" or self.path.startswith("/?"):
                self._send(200, _WEB_HTML.encode("utf-8"), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                with lock:
                    payload = {
                        "rater": args.rater,
                        "total": len(manifest["items"]),
                        "done": len(done),
                        "familiarity": dict(familiarity),
                        "out_path": str(out),
                        "next_item": build_next(),
                    }
                self._send(200, json.dumps(payload).encode("utf-8"), "application/json")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            with lock:
                if self.path == "/api/familiarity":
                    song, level = data.get("song"), data.get("level")
                    if level in ("high", "some", "none") and song:
                        familiarity[song] = level
                        with out.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps({"type": "familiarity", "rater": args.rater,
                                                 "song": song, "level": level}) + "\n")
                elif self.path == "/api/vote":
                    pid, choice = data.get("pair_id"), data.get("choice")
                    it = items_by_id.get(pid)
                    if it and choice == "skip":
                        skipped.add(pid)
                    elif it and choice in ("1", "2", "tie"):
                        first_id, second_id = it["display_order"]
                        row = {
                            "pair_id": pid,
                            "song": it["song"],
                            "rater": args.rater,
                            "display_order": [first_id, second_id],
                            "choice": choice,
                            "winner_id": first_id if choice == "1" else second_id if choice == "2" else "tie",
                            "viewed_reference": bool(data.get("viewed_reference", False)),
                            "note": data.get("note") or None,
                            "rated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        }
                        done[pid] = row
                        with out.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps(row) + "\n")
            self._send(200, b'{"ok": true}', "application/json")

    server = HTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Blind audit UI running at {url} (saving to {out}; Ctrl+C to stop)", flush=True)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


def _ablate_one_judge(manifest: dict, study: Path, judging: str, judge: str, out: Path,
                      args, runs_by_song: dict, base_by_song: dict,
                      verbatim_by_song: dict, settings_by_song: dict) -> tuple[Path, int, float]:
    cached: set[tuple] = set()
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if _valid_ablation_row(r):
                s = r.get("judge_settings") or {}
                cached.add(_ablation_cache_key(
                    r["judge"], r["a"], r["b"], r["a_input_sha256"], r["b_input_sha256"],
                    _norm_settings(s.get("temperature"), s.get("effort"), s.get("seed")),
                ))

    comparable, unmatched, todo = [], 0, []
    for it in manifest["items"]:
        slug = it["song"]
        pkey = pair_key(*it["display_order"])
        if (judge, pkey) not in base_by_song[slug]:
            unmatched += 1
            continue
        comparable.append(it)
        a_id, b_id = sorted(it["display_order"])
        runs = runs_by_song[slug]
        pm = pair_models(runs[a_id], runs[b_id])
        ah = _judge_input_hash(runs[a_id], pm, verbatim=verbatim_by_song[slug], include_check_notes=False)
        bh = _judge_input_hash(runs[b_id], pm, verbatim=verbatim_by_song[slug], include_check_notes=False)
        ck = _ablation_cache_key(judge, a_id, b_id, ah, bh, settings_by_song[slug])
        if ck not in cached:
            todo.append((it, a_id, b_id, ah, bh))

    est_cost, calls = _estimate_ablation_cost(study, [x[0] for x in todo], judge, judging)
    cost_str = f"~${est_cost:.2f}" if est_cost is not None else "unknown"
    print(f"Ablation (include_check_notes=False) with {judge}: "
          f"{len(todo)} pairs to judge ({len(comparable) - len(todo)} cached, {unmatched} without baseline), "
          f"{calls} API calls, estimated cost {cost_str} (mode={manifest['mode']}).", flush=True)
    if not args.run or not todo:
        if args.run and not todo:
            print(f"All comparable pairs for {judge} already cached in {out}", flush=True)
        return out, 0, 0.0

    write_lock = threading.Lock()
    local = threading.local()
    created_clients: list[OpenRouterClient] = []
    clients_lock = threading.Lock()

    def get_client(settings: tuple) -> OpenRouterClient:
        pool = getattr(local, "clients", None)
        if pool is None:
            pool = local.clients = {}
        if settings not in pool:
            client = OpenRouterClient(
                max_tokens=args.max_tokens, temperature=settings[0],
                effort=settings[1], seed=settings[2],
            )
            pool[settings] = client
            with clients_lock:
                created_clients.append(client)
        return pool[settings]

    def work(task):
        it, a_id, b_id, ah, bh = task
        slug = it["song"]
        settings = settings_by_song[slug]
        runs = runs_by_song[slug]
        rec = pairwise(runs[a_id], runs[b_id], get_client(settings), judge,
                       verbatim=verbatim_by_song[slug], include_check_notes=False)
        rec["pair_id"] = it["pair_id"]
        rec["song"] = slug
        rec["include_check_notes"] = False
        rec["a_input_sha256"] = ah
        rec["b_input_sha256"] = bh
        rec["judge_settings"] = {
            "temperature": settings[0], "effort": settings[1], "seed": settings[2],
        }
        return it["pair_id"], rec

    spent = 0.0
    done_n = 0
    try:
        with out.open("a", encoding="utf-8") as fh:
            with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
                futs = [pool.submit(work, task) for task in todo]
                for fut in as_completed(futs):
                    pair_id, rec = fut.result()
                    done_n += 1
                    spent += rec.get("known_cost") or 0.0
                    with write_lock:
                        fh.write(json.dumps(rec) + "\n")
                        fh.flush()
                    print(f"  [{done_n}/{len(todo)}] {judge} {pair_id}: "
                          f"status={rec['status']} score_a={rec['score_a']}", flush=True)
    finally:
        for client in created_clients:
            client._http.close()
    print(f"Saved {done_n} ablation judgments for {judge} to {out} (${spent:.2f} known cost)", flush=True)
    return out, done_n, spent


def cmd_ablate(args) -> int:
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    study = Path(manifest["study"])
    judging = manifest.get("judging", "judging")
    judges = list(dict.fromkeys(args.judge))
    if args.out and len(judges) > 1:
        raise SystemExit("--out can only be used with a single --judge")

    runs_by_song: dict[str, dict[str, dict]] = {}
    base_by_song: dict[str, dict[tuple[str, str], dict]] = {}
    verbatim_by_song: dict[str, bool] = {}
    settings_by_song: dict[str, tuple] = {}
    for slug in sorted({it["song"] for it in manifest["items"]}):
        lb, runs_by_song[slug] = _load_study_song(study, slug, judging)
        _, base_by_song[slug] = _baseline_scores(study, slug, judging)
        verbatim, base_settings = _baseline_settings(lb)
        verbatim_by_song[slug] = verbatim
        settings_by_song[slug] = (
            base_settings[0] if args.temperature is None else args.temperature,
            base_settings[1] if args.effort is None else args.effort,
            base_settings[2] if args.seed is None else args.seed,
        )

    for judge in judges:
        slug_safe = judge.replace("/", "_")
        out = args.out or args.manifest.with_name(f"{args.manifest.stem}.no-notes.{slug_safe}.jsonl")
        _ablate_one_judge(
            manifest, study, judging, judge, out, args,
            runs_by_song, base_by_song, verbatim_by_song, settings_by_song,
        )
    if not args.run:
        print("Dry run only — pass --run to execute API calls.")
    return 0


def summarize_audit(manifest: dict, ratings_paths: list[Path] | None = None,
                    ablation_paths: list[Path] | None = None,
                    baseline_judging: str = "judging-first-pass") -> dict:
    study = Path(manifest["study"])
    judging = manifest.get("judging", "judging")
    slugs = sorted({it["song"] for it in manifest["items"]})
    base: dict[tuple[str, str, str], dict] = {}
    runs_by_song: dict[str, dict[str, dict]] = {}
    verbatim_by_song: dict[str, bool] = {}
    judges: set[str] = set()
    for slug in slugs:
        lb, runs_by_song[slug] = _load_study_song(study, slug, judging)
        verbatim_by_song[slug], _ = _baseline_settings(lb)
        _, bscores = _baseline_scores(study, slug, judging)
        for (judge, pkey), val in bscores.items():
            base[(slug, judge, pkey)] = val
            judges.add(judge)

    def human_score(row: dict) -> float:
        first_id = pair_key(*row["display_order"]).split("|", 1)[0]
        if row["winner_id"] == "tie":
            return 0.5
        return 1.0 if row["winner_id"] == first_id else 0.0

    # Merge ratings across files by rater (latest entry wins if the same rater re-rated a pair).
    human_by_rater: dict[str, dict[str, float]] = defaultdict(dict)
    for p in ratings_paths or []:
        default_rater = p.stem
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("type") == "familiarity":
                continue
            rater = r.get("rater") or default_rater
            human_by_rater[rater][r["pair_id"]] = human_score(r)

    human_vs_judge = {}
    for rater, scores in sorted(human_by_rater.items()):
        per_j = {}
        for judge in sorted(judges):
            all_agree = all_n = dec_agree = dec_n = 0
            for it in manifest["items"]:
                if it["pair_id"] not in scores:
                    continue
                pkey = pair_key(*it["display_order"])
                b = base.get((it["song"], judge, pkey))
                if not b:
                    continue
                hs, js = _sign(scores[it["pair_id"]]), _sign(b["score"])
                all_n += 1
                all_agree += hs == js
                if b["consistent"] and js != 0 and hs != 0:
                    dec_n += 1
                    dec_agree += hs == js
            per_j[judge] = {
                "all_agree": all_agree, "all_total": all_n,
                "decided_agree": dec_agree, "decided_total": dec_n,
            }
        human_vs_judge[rater] = per_j

    human_pairs = []
    raters = sorted(human_by_rater)
    for i, r1 in enumerate(raters):
        for r2 in raters[i + 1:]:
            shared = set(human_by_rater[r1]) & set(human_by_rater[r2])
            agree = sum(_sign(human_by_rater[r1][pid]) == _sign(human_by_rater[r2][pid]) for pid in shared)
            human_pairs.append({"raters": [r1, r2], "pairs": len(shared), "agree": agree})

    # Precompute expected no-check-notes input hashes per manifest pair.
    expected_hashes: dict[tuple[str, str], tuple[str, str]] = {}
    for it in manifest["items"]:
        slug = it["song"]
        a_id, b_id = sorted(it["display_order"])
        runs = runs_by_song[slug]
        if a_id in runs and b_id in runs:
            pm = pair_models(runs[a_id], runs[b_id])
            ah = _judge_input_hash(runs[a_id], pm, verbatim=verbatim_by_song[slug], include_check_notes=False)
            bh = _judge_input_hash(runs[b_id], pm, verbatim=verbatim_by_song[slug], include_check_notes=False)
            expected_hashes[(slug, f"{a_id}|{b_id}")] = (ah, bh)

    # Aggregate valid ablation records across all provided ablation files before summarizing.
    by_judge_ablation: dict[str, dict[tuple[str, str], dict]] = defaultdict(dict)
    invalid_ablation_rows = 0
    for p in ablation_paths or []:
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if not _valid_ablation_row(r):
                invalid_ablation_rows += 1
                continue
            pkey = pair_key(r["a"], r["b"])
            first_id = pkey.split("|", 1)[0]
            a_hash = r["a_input_sha256"] if r["a"] == first_id else r["b_input_sha256"]
            b_hash = r["b_input_sha256"] if r["a"] == first_id else r["a_input_sha256"]
            song = r.get("song")
            matched_keys = [k for k, h in expected_hashes.items()
                            if k[1] == pkey and (song is None or k[0] == song) and h == (a_hash, b_hash)]
            if not matched_keys:
                invalid_ablation_rows += 1
                continue
            score = float(rec_score(r)) if r["a"] == first_id else 1.0 - float(rec_score(r))
            for mk in matched_keys:
                by_judge_ablation[r["judge"]][mk] = {"score": score, "consistent": bool(r.get("consistent"))}

    ablations = {}
    retest = _retest_noise_by_judge(study, slugs, judging, baseline_judging)
    max_reuse = max(Counter(rid for it in manifest["items"] for rid in it["display_order"]).values(), default=0)
    for judge, recs in sorted(by_judge_ablation.items()):
        total = changed = score_toward_dirtier = score_toward_cleaner = 0
        winner_flips = flip_toward_dirtier = flip_toward_cleaner = 0
        vs_human = {rater: {"closer": 0, "farther": 0} for rater in raters}
        for it in manifest["items"]:
            pkey = pair_key(*it["display_order"])
            mk = (it["song"], pkey)
            if mk not in recs:
                continue
            b = base.get((it["song"], judge, pkey))
            if not b:
                continue
            total += 1
            s_on, s_off = b["score"], recs[mk]["score"]
            if abs(s_off - s_on) > 1e-9:
                changed += 1
                first_id, second_id = pkey.split("|", 1)
                f1, f2 = it["checker_flags"][first_id], it["checker_flags"][second_id]
                if f1 != f2:
                    dirtier_is_first = f1 > f2
                    if (s_off > s_on) == dirtier_is_first:
                        score_toward_dirtier += 1
                    else:
                        score_toward_cleaner += 1
                if _sign(s_off) != _sign(s_on):
                    winner_flips += 1
                    if f1 != f2:
                        dirtier_is_first = f1 > f2
                        if (_sign(s_off) > _sign(s_on)) == dirtier_is_first:
                            flip_toward_dirtier += 1
                        else:
                            flip_toward_cleaner += 1
                for rater in raters:
                    if it["pair_id"] in human_by_rater[rater]:
                        hs = human_by_rater[rater][it["pair_id"]]
                        d_on, d_off = abs(s_on - hs), abs(s_off - hs)
                        if d_off < d_on:
                            vs_human[rater]["closer"] += 1
                        elif d_off > d_on:
                            vs_human[rater]["farther"] += 1
        ablations[judge] = {
            "pairs": total,
            "changed": changed,
            "score_toward_dirtier": score_toward_dirtier,
            "score_toward_cleaner": score_toward_cleaner,
            "score_sign_test_p": exact_two_sided_sign_p(score_toward_dirtier, score_toward_cleaner),
            "winner_flips": winner_flips,
            "flip_toward_dirtier": flip_toward_dirtier,
            "flip_toward_cleaner": flip_toward_cleaner,
            "flip_sign_test_p": exact_two_sided_sign_p(flip_toward_dirtier, flip_toward_cleaner),
            "vs_human": vs_human,
            "retest_noise": retest.get(judge),
        }

    return {
        "mode": manifest["mode"],
        "pairs": len(manifest["items"]),
        "max_song_reuse": max_reuse,
        "invalid_ablation_rows": invalid_ablation_rows,
        "human_vs_judge": human_vs_judge,
        "human_pairs": human_pairs,
        "ablations": ablations,
        "retest_noise": retest,
    }


def cmd_report(args) -> int:
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    rep = summarize_audit(manifest, args.ratings, args.ablation, args.baseline_judging)
    print(f"Audit manifest: {rep['pairs']} pairs (mode: {rep['mode']}, max song reuse: {rep['max_song_reuse']})")
    if rep["mode"] == "top-delta":
        print("Note: pairs are selected by largest checker-flag delta; shifts estimate the "
              "conditional effect on lopsided pairs, not the random-pair average.")
    if rep["max_song_reuse"] > 1:
        print("Note: some songs appear in more than one pair, so exact sign-test p-values are descriptive.")
    if rep["invalid_ablation_rows"]:
        print(f"Warning: ignored {rep['invalid_ablation_rows']} ablation row(s) that were unresolved "
              "or did not match include_check_notes=False and current input hashes.")
    if rep["retest_noise"]:
        print("\nPass-1 vs Pass-2 retest noise (byte-identical inputs, independent reruns):")
        for judge, (ch, n) in rep["retest_noise"].items():
            print(f"  {judge}: {ch}/{n} ({ch / n:.0%}) changed score")
    if rep["human_vs_judge"]:
        print("\nBlind human vs. baseline judges:")
        for rater, per_j in rep["human_vs_judge"].items():
            for judge, d in per_j.items():
                all_pct = f"{d['all_agree'] / d['all_total']:.0%}" if d["all_total"] else "–"
                dec_pct = f"{d['decided_agree'] / d['decided_total']:.0%}" if d["decided_total"] else "–"
                print(f"  {rater} vs {judge}: all {d['all_agree']}/{d['all_total']} ({all_pct}) · "
                      f"decided non-tie {d['decided_agree']}/{d['decided_total']} ({dec_pct})")
    if rep["human_pairs"]:
        print("\nHuman-vs-human overlap:")
        for hp in rep["human_pairs"]:
            pct = f"{hp['agree'] / hp['pairs']:.0%}" if hp["pairs"] else "–"
            print(f"  {' vs '.join(hp['raters'])}: {hp['agree']}/{hp['pairs']} ({pct})")
    if rep["ablations"]:
        print("\nCheck-notes removal ablation (notes-on -> notes-off):")
        for judge, d in rep["ablations"].items():
            sp = f"sign-test p={d['score_sign_test_p']:.4f}" if d["score_sign_test_p"] is not None else "p=n/a"
            fp = f"sign-test p={d['flip_sign_test_p']:.4f}" if d["flip_sign_test_p"] is not None else "p=n/a"
            print(f"  {judge}: {d['changed']}/{d['pairs']} score shifts · "
                  f"{d['score_toward_dirtier']} toward checker-dirtier vs {d['score_toward_cleaner']} toward cleaner ({sp})")
            print(f"    winner-direction flips: {d['winner_flips']} · "
                  f"{d['flip_toward_dirtier']} toward dirtier vs {d['flip_toward_cleaner']} toward cleaner ({fp})")
            for rater, vh in d["vs_human"].items():
                if vh["closer"] or vh["farther"]:
                    print(f"    vs {rater}: {vh['closer']} closer, {vh['farther']} farther")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("select", help="select a blind audit pair manifest")
    p.add_argument("study", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--per-song", type=int, default=20)
    p.add_argument("--mode", choices=["balanced", "top-delta"], default="balanced")
    p.add_argument("--max-song-reuse", type=int, default=2)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--judging", default="judging")
    p.set_defaults(func=cmd_select)

    p = sub.add_parser("rate", help="interactively blind-rate pairs in a manifest")
    p.add_argument("manifest", type=Path)
    p.add_argument("--rater", default="human1")
    p.add_argument("--out", type=Path)
    p.set_defaults(func=cmd_rate)

    p = sub.add_parser("web", help="launch a local side-by-side web UI for blind rating")
    p.add_argument("manifest", type=Path)
    p.add_argument("--rater", default="human1")
    p.add_argument("--out", type=Path)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-open", action="store_true", help="don't auto-open the browser")
    p.set_defaults(func=cmd_web)

    p = sub.add_parser("ablate", help="dry-run or run a checker-blind judge ablation on a manifest")
    p.add_argument("manifest", type=Path)
    p.add_argument("--judge", action="append", required=True, help="judge model id (repeatable)")
    p.add_argument("--run", action="store_true", help="execute API calls (default is dry-run)")
    p.add_argument("--jobs", type=int, default=4, help="concurrent pairs per judge (default: 4)")
    p.add_argument("--out", type=Path)
    p.add_argument("--temperature", type=float)
    p.add_argument("--effort", choices=["minimal", "low", "medium", "high"])
    p.add_argument("--seed", type=int)
    p.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    p.set_defaults(func=cmd_ablate)

    p = sub.add_parser("report", help="summarize human ratings and/or ablation results")
    p.add_argument("manifest", type=Path)
    p.add_argument("--ratings", type=Path, action="append", default=[])
    p.add_argument("--ablation", type=Path, action="append", default=[])
    p.add_argument("--baseline-judging", default="judging-first-pass")
    p.set_defaults(func=cmd_report)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
