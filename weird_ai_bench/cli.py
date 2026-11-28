"""weird-ai-bench command line."""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import random
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path

from .llm import DEFAULT_MAX_TOKENS, LLMError, OpenRouterClient
from .orchestrate import (
    CHORUS, GUIDANCE, NAMES, TRACKS, ConfigError, RunConfig, Song, reference_lines, render_sheet,
    rescore, save,
)
from .prompts import chorus_task, render_song_so_far, section_task, trade_line_task
from .scenario import bundled_scenarios, load_scenario
from .spec import RHYTHM_FORMATS, bundled_specs, describe_section, load_spec, slack_hints
from .verify import GATES, verify_section


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _client(args) -> OpenRouterClient:
    return OpenRouterClient(temperature=args.temperature, max_tokens=args.max_tokens,
                            effort=args.effort, seed=args.seed)


def _config(args, models=None, scenario=None, track=None) -> RunConfig:
    return RunConfig(
        models=list(models or args.model),
        scenario=scenario or args.scenario, names=args.names,
        personas=list(getattr(args, "persona", None) or []),
        chorus=args.chorus, presets=args.preset, track=track or args.track,
        guidance=args.guidance,
        rhythm=args.rhythm,
        max_retries=args.retries, tolerance=args.tolerance,
        gates=[g.strip() for g in args.gates.split(",") if g.strip()],
        spec=args.spec,
        temperature=args.temperature, effort=args.effort, seed=args.seed,
        max_tokens=args.max_tokens,
    )


def _common(p: argparse.ArgumentParser, single: bool = True) -> None:
    if single:
        p.add_argument("--scenario", default="each_other",
                       help=f"bundled scenario ({', '.join(bundled_scenarios())}) or a YAML path")
        p.add_argument("--track", choices=TRACKS, default="strict")
    p.add_argument("--names", choices=NAMES, default="real")
    p.add_argument("--guidance", choices=GUIDANCE, default="full",
                   help="none: prompts give only the reference lyrics and line counts, no song "
                        "map; needs --track freeform (matrix: --tracks freeform)")
    p.add_argument("--rhythm", choices=RHYTHM_FORMATS, default="none",
                   help="optional timing prompt format; needs a fully timed prosody template and guidance=full")
    p.add_argument("--chorus", default="auto",
                   help=f"{', '.join(CHORUS)}, or the singer number that writes it. auto: a preset "
                        "chorus if supplied, otherwise the chorus's first singer; original: the "
                        "source chorus in the song YAML")
    p.add_argument("--preset", action="append", default=[],
                   help="prewritten sections YAML file or bundled ID; repeat for multiple presets")
    p.add_argument("--retries", type=int, default=3, help="strict track: retries per part")
    p.add_argument("--tolerance", type=int, default=0,
                   help="allowed syllable miss per line (not with prosody settings)")
    p.add_argument("--gates", default=",".join(GATES),
                   help=f"strict track: checks that must pass (default: all of {','.join(GATES)})")
    p.add_argument("--spec", default="two_voices", help="bundled spec id or a YAML path")
    p.add_argument("--temperature", type=float)
    p.add_argument("--effort", choices=["minimal", "low", "medium", "high"],
                   help="reasoning effort, for models that support it")
    p.add_argument("--seed", type=int)
    p.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    p.add_argument("--out", default="runs", help="directory for transcripts")
    p.add_argument("--judge", help="judge model id; scores each song after it's written")


def cmd_run(args) -> int:
    cfg = _config(args)
    try:
        song = Song(cfg, None)
    except (ConfigError, ValueError, OSError) as e:
        _log(f"error: {e}")
        return 2
    if args.dry_run:
        spec = song.spec
        for s in song.singers:
            print(f"===== system prompt, singer {s} =====\n{song.threads[s][0]['content']}\n")
        first = next((k for k in spec.generation_order if k not in song.written), None)
        if first is not None:
            sec = spec.sections[first]
            so_far = render_song_so_far(spec, cfg, song.written, song.authors)
            task = (chorus_task(spec, cfg, sec, so_far) if sec.is_chorus else
                    trade_line_task(spec, cfg, sec, 0, so_far) if sec.is_trade else
                    section_task(spec, cfg, sec, so_far))
            print(f"===== first task =====\n{task}")
        return 0
    try:
        client = _client(args)
        song.client = client
        _log(f"{' x '.join(cfg.models)} · {song.scenario.id} · {cfg.names} · "
             f"chorus {cfg.chorus} · {cfg.track}")
        song.log = _log
        try:
            result = song.run()
        except LLMError as e:
            # Save what was written. A model failure counts against the model; a provider
            # failure is kept for the record but left out of rankings, so it can be rerun.
            jp, _ = save(song.failed_result(str(e), e.kind), args.out)
            _log(f"error: {e}\nsaved the partial song to {jp}")
            return 1
        # Preserve paid generation even if optional judging fails.
        jp, mp = save(result, args.out)
        _log(f"saved {jp} and {mp}")
        if args.judge:
            from .judge import rubric
            result["judge"] = rubric(result, client, args.judge)
            save(result, args.out)
    except (LLMError, ConfigError) as e:
        _log(f"error: {e}")
        return 1
    print(render_sheet(result))
    return 0


def _run_one(args, cfg: RunConfig) -> dict:
    client = _client(args)
    if cfg.seed is not None:
        client.seed = cfg.seed  # each sample has its own
    song = Song(cfg, client)
    try:
        result = song.run()
    except LLMError as e:
        result = song.failed_result(str(e), e.kind)
        save(result, args.out)
        return result
    save(result, args.out)
    if args.judge:
        from .judge import rubric
        result["judge"] = rubric(result, client, args.judge)
        save(result, args.out)
    return result


def lineups(models: list[str], singers: int, include_self: bool = False,
            limit: int | None = None, seed: int = 0) -> list[tuple[str, ...]]:
    """Ordered lineups, one model per singer. A limit samples lineups so that each
    model fills each singer slot as evenly as possible."""
    pool = (list(itertools.product(models, repeat=singers)) if include_self
            else list(itertools.permutations(models, singers)))
    if limit is None or limit >= len(pool):
        return pool
    random.Random(seed).shuffle(pool)
    counts: dict[tuple[int, str], int] = defaultdict(int)
    chosen = []
    for _ in range(limit):
        best = min(pool, key=lambda lu: sum(counts[(i, m)] for i, m in enumerate(lu)))
        pool.remove(best)
        chosen.append(best)
        for i, m in enumerate(best):
            counts[(i, m)] += 1
    return chosen


def cmd_matrix(args) -> int:
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    tracks = [t.strip() for t in args.tracks.split(",")]
    try:
        spec = load_spec(args.spec)
        scenarios = [(x.strip(), load_scenario(x.strip())) for x in args.scenarios.split(",") if x.strip()]
    except (OSError, ValueError) as e:
        _log(f"error: {e}")
        return 2
    casts = lineups(models, spec.singers, args.include_self, args.max_lineups, args.seed or 0)
    if not casts:
        _log(f"error: {spec.id} has {spec.singers} singers; give at least that many models "
             f"or use --include-self")
        return 2
    jobs = []
    for cast, (name, sc), track in itertools.product(casts, scenarios, tracks):
        cfg = _config(args, cast, name, track)
        try:
            cfg.validate(spec, sc)
        except ConfigError as e:
            _log(f"skip {' x '.join(cast)} {sc.id}: {e}")
            continue
        # A distinct seed per sample, or providers that honor seeds repeat the same song.
        jobs += [replace(cfg, seed=None if cfg.seed is None else cfg.seed + i)
                 for i in range(args.samples)]
    _log(f"{len(jobs)} songs across {len(casts)} lineups")
    if args.dry_run:
        for c in jobs:
            print(f"{' x '.join(c.models)} · {c.scenario} · {c.track}")
        return 0
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows, failures = [], 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(_run_one, args, replace(c, personas=list(c.personas))): c for c in jobs}
        for i, f in enumerate(as_completed(futs), 1):
            c = futs[f]
            try:
                r = f.result()
            except Exception as e:  # keep the sweep going
                failures += 1
                _log(f"[{i}/{len(jobs)}] FAILED {' x '.join(c.models)} {c.scenario} {c.track}: {e}")
                continue
            if "failed" in r:
                failures += 1
            b = r["scores"]["by_singer"].values()
            per = lambda k: ";".join("" if x[k] is None else f"{x[k]:.3f}" for x in b)
            row = {"id": r["id"], "spec": r["spec"], "models": ";".join(c.models),
                   "scenario": r["scenario_snapshot"]["id"], "names": c.names,
                   "chorus": r["config"]["chorus"], "track": c.track, "guidance": c.guidance, "rhythm": c.rhythm,
                   "adherence": per("adherence"), "first_try": per("first_try_pass_rate"),
                   "strict_pass": r["scores"]["strict_pass"], "failed": "failed" in r,
                   "cost": r["usage"]["cost"],
                   "judge_overall": r.get("judge", {}).get("scores", {}).get("overall")}
            rows.append(row)
            status = f"FAILED (saved): {r['failed']['error']}" if "failed" in r else "done"
            _log(f"[{i}/{len(jobs)}] {' x '.join(c.models)} {c.scenario} {c.track} {status}")
    if rows:
        csv_path = out / "matrix.csv"
        new = not csv_path.exists()
        fields = list(rows[0])
        if not new:
            with csv_path.open(newline="") as fh:
                header = next(csv.reader(fh), None)
            if header and header != fields:
                csv_path = out / "matrix-v2.csv"
                new = not csv_path.exists()
                _log(f"matrix.csv has older columns; writing to {csv_path.name} instead")
        with csv_path.open("a", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fields)
            if new:
                w.writeheader()
            w.writerows(rows)
        _log(f"wrote {len(rows)} rows to {csv_path}")
    return 1 if failures else 0


def cmd_check(args) -> int:
    spec = load_spec(args.spec)
    if args.tolerance < 0:
        _log("error: tolerance must be a whole number 0 or more")
        return 2
    if args.tolerance and spec.uses_prosody:
        _log("error: a template with prosody settings cannot use --tolerance")
        return 2
    text = Path(args.file).read_text() if args.file != "-" else sys.stdin.read()
    sections: dict[str, list[str]] = {}
    current = args.section
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("[") and s.endswith("]") and s[1:-1].strip().lower() in spec.sections:
            current = s[1:-1].strip().lower()
            continue
        if s and current:
            sections.setdefault(current, []).append(s)
    if not sections:
        _log("error: give --section, or mark sections with lines like [verse1]")
        return 2
    hook = next(
        (text for key in spec.generation_order
         for line, text in zip(spec.sections[key].lines, sections.get(key, []))
         if line.hook),
        None,
    )
    reference = reference_lines(spec)
    ok = True
    for key, lines in sections.items():
        sec = spec.sections[key]
        rep = verify_section(lines, sec, spec.syllable_overrides, args.tolerance, hook=hook,
                             reference=reference)
        print(f"== {sec.label} ==")
        for l in rep.lines:
            fits = f" ({max(l.target - l.under, 1)}-{l.target + l.over})" if l.under or l.over else ""
            marks = [f"{l.count}/{l.target}{fits} syl"
                     + ("" if l.syllables_ok else " ✗")]
            if l.setting_name is not None:
                marks.append(f"setting: {l.setting_name}; notes per syllable: {l.note_spans}")
                marks.append("allowed counts: " + " or ".join(map(str, l.allowed_counts)))
            if l.stress_required and not l.syllables_ok:
                marks.append("stress n/a")
            elif l.stress_required:
                marks.append(f"stress {l.stress_hits}/{l.stress_required}" + ("" if l.stress_ok else " ✗"))
            if l.rhyme_ok is not None:
                marks.append(f"rhyme {l.rhyme_group}: {l.rhyme_level}" + ("" if l.rhyme_ok else " ✗"))
            if l.split_ok is not None and l.syllables_ok:
                marks.append("split ok" if l.split_ok else "split ✗")
            if l.rest_boundary_ok is False:
                marks.append("diagnostic: a word crosses a timed rest")
            if l.internal_ok is not None:
                marks.append("internal rhyme ok" if l.internal_ok else "internal rhyme ✗")
            if l.copied:
                marks.append("copied ✗")
            if l.guessed_words:
                marks.append("guessed: " + ", ".join(l.guessed_words))
            print(f"{l.index:>2}. {l.text}\n    " + " · ".join(marks))
        errs = rep.errors(GATES)
        if errs:
            ok = False
            print("Issues:\n" + "\n".join(f"  - {e}" for e in errs))
        print(f"Adherence: {rep.scores()['overall']:.0%}\n")
    return 0 if ok else 1


def cmd_judge(args) -> int:
    from .judge import rubric
    client = OpenRouterClient(max_tokens=args.max_tokens)
    for p in args.runs:
        r = json.loads(Path(p).read_text())
        r["judge"] = rubric(r, client, args.judge)
        Path(p).write_text(json.dumps(r, indent=2))
        Path(p).with_suffix(".md").write_text(render_sheet(r))
        s = r["judge"]["scores"]
        print(f"{Path(p).name}: overall {s.get('overall')}  " +
              "  ".join(f"{k} {v}" for k, v in s.items() if k != "overall"))
        if "warning" in r["judge"]:
            _log("warning: " + r["judge"]["warning"])
    return 0


def cmd_export_song(args) -> int:
    from .export_song import export_song
    try:
        manifest = export_song(args.run, args.audio_map, args.out)
    except (ValueError, OSError) as e:
        _log(f"error: {e}")
        return 2
    print(f"Wrote {manifest.parent}")
    return 0


def cmd_rescore(args) -> int:
    from .leaderboard import load_runs
    try:
        spec = load_spec(args.spec) if args.spec else None
    except (OSError, ValueError) as e:
        _log(f"error: {e}")
        return 2
    runs = load_runs(args.paths)
    if not runs:
        _log("no runs found")
        return 1
    failed = 0
    for r in runs:
        path = Path(r.pop("_path"))
        try:
            new = rescore(r, spec)
        except ValueError as e:
            _log(f"{path.name}: {e}")
            failed += 1
            continue
        path.write_text(json.dumps(new, indent=2))
        path.with_suffix(".md").write_text(render_sheet(new))
        change = "  ".join(
            f"{b['model']} {_pct(r['scores']['by_singer'][s]['adherence'])}->{_pct(b['adherence'])}"
            for s, b in new["scores"]["by_singer"].items())
        print(f"{path.name}: {change}")
    return 1 if failed else 0


def _pct(v) -> str:
    return "–" if v is None else f"{v:.0%}"


def _mixed_versions(runs: list[dict]) -> bool:
    versions = sorted({r.get("scoring_version", 1) for r in runs})
    if len(versions) > 1:
        _log(f"error: these runs were scored under different rules (versions "
             f"{', '.join(map(str, versions))}); run `weird-ai-bench rescore` on them first")
    return len(versions) > 1


PREFLIGHT_PROMPT = ("Write one line of exactly seven syllables about a cat asleep in the sun. "
                    "Count carefully. Reply with the line only.")


def preflight_one(client, model: str, long: bool) -> dict:
    """One small call (and optionally a judge-sized one) to check a model before paid runs.

    `cost` adds up every call made, including the judge-sized one; `missing_cost_calls` counts
    calls whose cost the provider didn't report. `reasoning_tokens` is None when the provider
    doesn't report them, which is different from a model that reported zero.
    """
    row = {"model": model, "ok": False, "reasoning_tokens": None, "latency_s": None,
           "cost": None, "missing_cost_calls": 0, "long_ok": None, "error": None}

    def add_cost(comp):
        if comp.cost is None:
            row["missing_cost_calls"] += 1
        else:
            row["cost"] = (row["cost"] or 0.0) + comp.cost

    try:
        comp = client.complete(model, [{"role": "user", "content": PREFLIGHT_PROMPT}])
        row.update(ok=True, reasoning_tokens=comp.reasoning_tokens, latency_s=round(comp.latency_s, 1))
        add_cost(comp)
    except LLMError as exc:
        row["error"] = str(exc)
        return row
    if long:
        # About the size of a pairwise judging prompt, to surface size-dependent rate limits.
        filler = "The quick brown fox jumps over the lazy dog. " * 2200
        try:
            add_cost(client.complete(model, [{"role": "user", "content": filler + "\nReply with the word ok."}]))
            row["long_ok"] = True
        except LLMError as exc:
            row.update(long_ok=False, error=str(exc))
    return row


def cmd_preflight(args) -> int:
    client = _client(args)
    with ThreadPoolExecutor(max_workers=min(8, len(args.models))) as ex:
        rows = list(ex.map(lambda m: preflight_one(client, m, args.long), args.models))
    problems = 0
    print(f"{'model':45} {'call':6} {'reasoning':>9} {'latency':>8} {'cost':>9}" + ("  judge-size" if args.long else ""))
    for r in rows:
        # Only a reported zero means no reasoning; an unreported count can't tell either way.
        silent = bool(args.effort) and r["ok"] and r["reasoning_tokens"] == 0
        unreported = bool(args.effort) and r["ok"] and r["reasoning_tokens"] is None
        bad = not r["ok"] or silent or r["long_ok"] is False
        problems += bad
        cost = (f"${r['cost']:.4f}" if r["cost"] is not None else "-") + ("+" if r["missing_cost_calls"] else "")
        reasoning = (r["reasoning_tokens"] if r["reasoning_tokens"] is not None
                     else "?" if r["ok"] else "-")
        line = (f"{r['model']:45} {'ok' if r['ok'] else 'FAIL':6} "
                f"{reasoning:>9} "
                f"{str(r['latency_s']) + 's' if r['latency_s'] is not None else '-':>8} {cost:>9}")
        if args.long:
            line += "  " + {True: "ok", False: "FAIL", None: "-"}[r["long_ok"]]
        print(line)
        if silent:
            print(f"    no reasoning tokens at effort {args.effort}: this model may not reason at this "
                  f"setting, so it would be compared at a disadvantage")
        if unreported:
            print(f"    the provider didn't report reasoning tokens, so preflight can't confirm this "
                  f"model reasons at effort {args.effort}")
        if r["missing_cost_calls"]:
            print(f"    {r['missing_cost_calls']} call(s) without cost data; the cost shown is a floor")
        if r["error"]:
            print(f"    {r['error'][:300]}")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(rows, indent=2))
    _log(f"{len(rows) - problems} of {len(rows)} models ready")
    return 1 if problems else 0


def cmd_stats(args) -> int:
    from .leaderboard import gate_stats, load_runs
    runs = load_runs(args.paths)
    if _mixed_versions(runs):
        return 2
    rows = gate_stats(runs)
    if not rows:
        _log("no runs found")
        return 1
    f = lambda v: "–" if v is None else f"{v:.0%}"
    num = lambda v: "–" if v is None else f"{v:.1f}"
    tok = lambda v: "–" if v is None else f"{v:,.0f}"
    print(f"{'spec':<16} {'model':<36} {'track':<9} {'guidance':<8} {'rhythm':<8} {'songs':>5} {'failed':>6} "
          f"{'adher.':>7} {'1st-try':>8} {'final':>6} {'retries':>8} {'judge':>6} "
          f"{'out tok':>8} {'reasoning':>9}")
    for r in rows:
        print(f"{r['spec']:<16} {r['model']:<36} {r['track']:<9} {r['guidance']:<8} {r['rhythm']:<8} {r['songs']:>5} "
              f"{r['failed']:>6} {f(r['adherence']):>7} {f(r['first_try_pass']):>8} "
              f"{f(r['final_pass']):>6} {num(r['retries_per_song']):>8} {num(r['judge_overall']):>6} "
              f"{tok(r['output_tokens_per_song']):>8} {tok(r['reasoning_tokens_per_song']):>9}")
    print("Out tok is output tokens per song, reasoning included; reasoning shows only when the "
          "provider reported it for every call.")
    if args.csv:
        with open(args.csv, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    return 0


def cmd_leaderboard(args) -> int:
    from .leaderboard import leaderboard, load_runs
    runs = load_runs(args.paths)
    if len(runs) < 2:
        _log("need at least two runs")
        return 1
    if _mixed_versions(runs):
        return 2
    if args.max_judges_per_pair is not None and args.max_judges_per_pair < 1:
        _log("--max-judges-per-pair must be at least 1")
        return 2
    if args.cached_only:
        client = argparse.Namespace(temperature=args.temperature, effort=args.effort,
                                    seed=args.judge_seed)
    else:
        client = OpenRouterClient(max_tokens=args.max_tokens, temperature=args.temperature,
                                  effort=args.effort, seed=args.judge_seed)
    first = Path(args.paths[0])
    cache = (first if first.is_dir() else first.parent) / "judgments.jsonl"
    judges = args.judge[0] if len(args.judge) == 1 else args.judge
    if not 0 <= args.second_judge_share <= 1:
        _log("--second-judge-share must be between 0 and 1")
        return 2
    schedule = Path(args.schedule) if args.schedule else None
    saved = json.loads(schedule.read_text()) if schedule and schedule.exists() else {}
    keep = [tuple(p) for p in saved["pairs"]] if "pairs" in saved else None
    lb = leaderboard(runs, client, judges, cache, max_pairs=args.max_pairs,
                     seed=args.seed or 0, mix=args.mix, log=_log, bootstrap=args.bootstrap,
                     prior_sd=args.prior_sd, cached_only=args.cached_only,
                     max_judges=args.max_judges_per_pair,
                     keep_pairs=keep, keep_judges=saved.get("judges"),
                     second_judge_share=args.second_judge_share, sensitivity=args.sensitivity,
                     held_out_panel=args.held_out_panel,
                     include_check_notes=not args.no_check_notes)
    if schedule:
        schedule.parent.mkdir(parents=True, exist_ok=True)
        # Pairs and their judges both stay fixed, so adding a judge or songs later never
        # moves a paid verdict to another judge.
        judged = {**saved.get("judges", {}), **lb.get("assignments", {})}
        schedule.write_text(json.dumps({"pairs": lb["schedule"], "judges": judged}, indent=1) + "\n",
                            encoding="utf-8")
    if args.json_out:
        destination = Path(args.json_out)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(lb, indent=2) + "\n", encoding="utf-8")
    for w in lb["warnings"]:
        _log(f"warning: {w}")
    flips = "" if lb["flip_rate"] is None else f" · judge flipped with order on {lb['flip_rate']:.0%}"
    forfeits = f" ({lb['forfeits']} forfeits by failed songs)" if lb["forfeits"] else ""
    agree = ("" if lb.get("judge_agreement") is None
             else f" · judges agreed on {lb['judge_agreement']:.0%} of shared pairs")
    print(f"Judge: {lb['judge']} · {lb['pairs']} pairwise comparisons{forfeits}{flips}{agree}\n")
    print(f"Scheduled: {lb['scheduled_pairs']} pairs · skipped: {lb['skipped_pairs']} pairs · "
          f"unresolved: {lb['unresolved_judgments']} judge-pair judgments")
    for judge, summary in lb["by_judge"].items():
        print(f"  {judge}: {summary['resolved']}/{summary['scheduled']} resolved · "
              f"{summary['ties']} explicit ties · {summary['order_flips']} order flips "
              f"({summary['flips_to_first_shown']} to the first-shown song, "
              f"{summary['flips_to_second_shown']} to the second) · "
              f"{summary['unattempted']} unattempted · {summary['missing_cached']} missing cached")
    cost = lb["new_judging_cost"]
    print(f"New judging calls: ${cost['known_cost']:.4f} known cost · "
          f"{cost['missing_cost_calls']} calls without cost data\n")
    if not lb["table"]:
        return 1
    ci = lb["table"][0]["elo_lo"] is not None
    print(f"{'#':>2}  {'model':<44} {'elo':>5} " + (f"{'95% interval':>13} " if ci else "")
          + f"{'games':>6} {'win%':>6} {'adher':>6} {'syll':>6} {'copy':>6}")
    for i, r in enumerate(lb["table"], 1):
        band = f"{r['elo_lo']:>6}-{r['elo_hi']:<6} " if ci else ""
        win = "–" if r["win_rate"] is None else f"{r['win_rate']:.0%}"
        adherence = _pct(r.get("adherence"))
        metrics = r.get("metrics") or {}
        syllables = _pct(metrics.get("syllables", {}).get("rate"))
        copied = _pct(metrics.get("copy_rate"))
        print(f"{i:>2}  {r['model']:<44} {r['elo']:>5} {band}{r['games']:>6} {win:>6} "
              f"{adherence:>6} {syllables:>6} {copied:>6}")
    if ci:
        kinds = (lb.get("analysis") or {}).get("resampled_songs") or {}
        how = []
        if kinds.get("within_cell"):
            how.append(f"{kinds['within_cell']} songs among their repeats")
        if kinds.get("across_groups"):
            how.append(f"{kinds['across_groups']} unrepeated songs among their model's other songs")
        if kinds.get("fixed"):
            how.append(f"{kinds['fixed']} left fixed")
        if kinds.get("within_cell") or kinds.get("across_groups"):
            print("\nIntervals resample songs (" + ", ".join(how) + "); they hold "
                  "the judges and templates fixed, so treat them as rough. Overlap is not a ranking test:")
        else:
            print("\nIntervals resample the compared pairs (every lineup has only one song); they hold "
                  "the judges and templates fixed, so treat them as rough. Overlap is not a ranking test:")
        for a in lb.get("adjacent") or []:
            print(f"  {a['higher']} stays ahead of {a['lower']} in {a['ahead_share']:.0%} of resamples "
                  f"(difference {a['elo_diff']:+} Elo, {a['elo_diff_lo']:+} to {a['elo_diff_hi']:+})")
    if lb.get("judge_pairs"):
        print("\nJudges on the same pairs:")
        for jp in lb["judge_pairs"]:
            print(f"  {' vs '.join(jp['judges'])}: leaned the same way on {jp['agree']:.0%} of "
                  f"{jp['pairs']} pairs")
    if lb.get("sensitivity"):
        print("\nRank range across sensitivity refits (prior, each judge, song, scenario left out, "
              "flipped verdicts left out):")
        for m, (best, worst) in lb["sensitivity"]["rank_range"].items():
            print(f"  {m:<44} {best}-{worst}")
    print("Adher is composite adherence; syll is count-pass (including declared slack); copy is the share of\n"
          "checked lines copied from the original, which can still pass syll.\n"
          "These diagnostics are separate from the judged ranking; JSON includes exact counts, denominators and copying flags.")
    return 0


def cmd_draft(args) -> int:
    from .draft import draft
    path = Path(args.file)
    title = args.title or path.stem.replace("_", " ").replace("-", " ").title()
    try:
        text, spec = draft(path.read_text(encoding="utf-8"), title, args.artist or "", args.id)
    except (OSError, ValueError) as e:
        _log(f"error: {e}")
        return 2
    if not args.out:
        print(text, end="")
        return 0
    out = Path(args.out)
    if out.exists() and not args.force:
        _log(f"error: {out} exists; pass --force to replace it")
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    todos = text.count("# TODO:")
    _log(f"wrote {out}: {len(spec.sections)} sections, "
         f"{sum(len(s.lines) for s in spec.sections.values())} lines"
         + (f", {todos} TODOs to check" if todos else ""))
    return 0


def cmd_spec(args) -> int:
    spec = load_spec(args.spec)
    print(f'"{spec.title}" ({spec.artist})\n')
    for key in spec.generation_order:
        print(f"[{key}] " + describe_section(spec.sections[key], args.rhythm) + "\n")
    for hint in slack_hints(spec):
        print(f"hint: {hint}")
    return 0


def cmd_songs(args) -> int:
    for name in bundled_specs():
        spec = load_spec(name)
        print(f"{name}: {spec.title} ({spec.artist}), {spec.singers} "
              f"singer{'s' if spec.singers != 1 else ''}")
    return 0


def cmd_scenarios(args) -> int:
    for name in bundled_scenarios():
        sc = load_scenario(name)
        most = sc.max_singers or "any"
        print(f"{name} ({sc.min_singers} to {most} singers): {sc.text.strip() or '(no framing)'}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="weird-ai-bench", description="Parody song benchmark for LLMs.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="write one song")
    p.add_argument("--model", action="append", required=True,
                   help="OpenRouter id; repeat once per singer, in singer order")
    p.add_argument("--persona", action="append",
                   help="singer name; repeat once per singer (names=assigned, or override for real)")
    p.add_argument("--dry-run", action="store_true", help="print the prompts; call nothing")
    _common(p)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("matrix", help="sweep model lineups and settings")
    p.add_argument("--models", required=True, help="comma-separated OpenRouter ids")
    p.add_argument("--scenarios", default="each_other", help="comma list of scenario ids or YAML paths")
    p.add_argument("--tracks", default="strict", help=f"comma list of {','.join(TRACKS)}")
    p.add_argument("--samples", type=int, default=1, help="songs per configuration")
    p.add_argument("--include-self", action="store_true",
                   help="allow a model to fill more than one singer slot")
    p.add_argument("--max-lineups", type=int,
                   help="sample this many lineups, balancing each model across singer slots")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--dry-run", action="store_true", help="list the jobs; call nothing")
    _common(p, single=False)
    p.set_defaults(func=cmd_matrix)

    p = sub.add_parser("check", help="check lyrics you wrote against the spec")
    p.add_argument("file", help="lyrics file, or - for stdin")
    p.add_argument("--section", help="section key, if the file has no [section] headers")
    p.add_argument("--spec", default="two_voices")
    p.add_argument("--tolerance", type=int, default=0)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("judge", help="rubric-score saved runs")
    p.add_argument("runs", nargs="+")
    p.add_argument("--judge", required=True)
    p.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    p.set_defaults(func=cmd_judge)

    p = sub.add_parser("export-song", help="write YingMusic-Singer-Plus inputs for one run (no audio)")
    p.add_argument("run", help="a saved run JSON")
    p.add_argument("--audio-map", required=True, help="YAML listing the vocal clips; see docs/song-export.md")
    p.add_argument("--out", required=True, help="output directory; must not exist yet")
    p.set_defaults(func=cmd_export_song)

    p = sub.add_parser("rescore", help="re-check saved runs under the current rules (no model calls)")
    p.add_argument("paths", nargs="+", help="run files or directories")
    p.add_argument("--spec", help="score against this revised template (same sections and line "
                                  "counts); it replaces each run's snapshot")
    p.set_defaults(func=cmd_rescore)

    p = sub.add_parser("stats", help="gate stats per model (no judge calls)")
    p.add_argument("paths", nargs="+", help="run files or directories")
    p.add_argument("--csv", help="also write the table to this CSV")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("leaderboard", help="pairwise-judge runs and rank models")
    p.add_argument("paths", nargs="+", help="run files or directories")
    p.add_argument("--judge", required=True, action="append",
                   help="judge model id; repeat for a panel, where each pair skips judges "
                        "from its singers' families")
    p.add_argument("--max-pairs", type=int, default=200)
    p.add_argument("--schedule", help="pair schedule to build on: pairs in this file keep their "
                   "judges, new balanced pairs fill up to --max-pairs, and the result is saved back")
    p.add_argument("--max-judges-per-pair", type=int,
                   help="with a panel, judge each pair with at most this many of its eligible "
                        "judges, picked by a hash of the pair so reruns keep them")
    p.add_argument("--held-out-panel", action="store_true",
                   help="show verbatim lyrics with writer labels hidden; the first held-out judge "
                        "reads every pair, the second a prescheduled quarter")
    p.add_argument("--second-judge-share", type=float, default=0.0,
                   help="with --max-judges-per-pair, give this share of the pairs one judge more, "
                        "covering every group and writer-family pairing, to compare judges on the "
                        "same songs")
    p.add_argument("--sensitivity", action="store_true",
                   help="refit with a tighter and looser prior and with each judge, song, scenario, "
                        "and the order-flipped verdicts left out; reports each model's rank range")
    p.add_argument("--json-out", help="save leaderboard data, including raw judge replies that may quote "
                   "private lyrics; keep this export local")
    p.add_argument("--mix", action="store_true", help="compare across settings, not just within")
    p.add_argument("--bootstrap", type=int, default=200,
                   help="bootstrap resamples for the 95%% intervals (0 turns them off)")
    p.add_argument("--prior-sd", type=float, default=1.0,
                   help="spread of the prior on model strengths, in logits")
    p.add_argument("--seed", type=int)
    p.add_argument("--temperature", type=float, help="judge sampling temperature")
    p.add_argument("--effort", choices=["minimal", "low", "medium", "high"],
                   help="judge reasoning effort, for models that support it")
    p.add_argument("--judge-seed", type=int, help="sampling seed passed to the judge model")
    p.add_argument("--no-check-notes", action="store_true",
                   help="hide automated check results from the judge prompt (for checker-blind judging or ablations)")
    p.add_argument("--cached-only", action="store_true",
                   help="refit from cached judgments only; make no API calls")
    p.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    p.set_defaults(func=cmd_leaderboard)

    p = sub.add_parser("preflight", help="check that models answer and reason before a paid run (a few cents)")
    p.add_argument("models", nargs="+", help="OpenRouter ids")
    p.add_argument("--effort", choices=["minimal", "low", "medium", "high"],
                   help="reasoning effort to check; flags models that report no reasoning at it")
    p.add_argument("--long", action="store_true", help="also send one judge-sized (~20k token) prompt")
    p.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    p.add_argument("--temperature", type=float)
    p.add_argument("--seed", type=int)
    p.add_argument("--json-out", help="save the results as JSON")
    p.set_defaults(func=cmd_preflight)

    p = sub.add_parser("draft", help="draft a song template from a lyrics file, for you to review")
    p.add_argument("file", help="lyrics, with [Section] headers or blank lines between sections")
    p.add_argument("--out", help="YAML path to write, such as songs/local/my-song.yaml; "
                                 "default: print it")
    p.add_argument("--title", help="song title (default: from the file name)")
    p.add_argument("--artist")
    p.add_argument("--id", help="template id (default: from the title)")
    p.add_argument("--force", action="store_true", help="replace an existing --out file")
    p.set_defaults(func=cmd_draft)

    p = sub.add_parser("spec", help="show the song map")
    p.add_argument("--rhythm", choices=RHYTHM_FORMATS, default="none")
    p.add_argument("--spec", default="two_voices")
    p.set_defaults(func=cmd_spec)

    p = sub.add_parser("songs", help="list bundled song templates; custom YAML files use --spec")
    p.set_defaults(func=cmd_songs)

    p = sub.add_parser("scenarios", help="list bundled scenarios; custom YAML files use --scenario")
    p.set_defaults(func=cmd_scenarios)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
