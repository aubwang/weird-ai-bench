"""Aggregate runs: gate stats per model, and a pairwise leaderboard."""

from __future__ import annotations

import hashlib
import heapq
import itertools
import json
import math
import random
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from .judge import JUDGE_VERSION, judge_inputs, pair_models, pairwise, score_from_votes
from .llm import family
from .metrics import METRICS_VERSION, RATE_METRICS
from .spec import result_spec
from .verify import GATES


def load_runs(paths: list[str]) -> list[dict]:
    files: list[Path] = []
    for p in paths:
        pp = Path(p)
        files += sorted(pp.glob("*.json")) if pp.is_dir() else [pp]
    runs = []
    for f in files:
        try:
            d = json.loads(f.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(d, dict) and d.get("version") == 2 and "parts" in d:
            d["_path"] = str(f)
            runs.append(d)
    return runs


# Runs saved before failures recorded their kind: recognisable service errors are the
# provider's; anything else keeps the old rule and counts against the model.
_PROVIDER_FAILURE_TEXT = ("HTTP 4", "HTTP 5", "network error", "upstream_status", "high demand",
                          "'code': 5", "'code': 429", "'code': 408", "rate limit", "overloaded")


def failure_kind(run: dict) -> str | None:
    """None for a finished song, else "provider" or "model" (see llm.LLMError).

    A song saved before replies with no lyrics stopped it (some ran out of tokens mid-working)
    finished with an empty section; it counts as the model's failure too.
    """
    failed = run.get("failed")
    if not failed:
        return "model" if empty_turn(run) else None
    if failed.get("kind") in ("provider", "model"):
        return failed["kind"]
    error = failed.get("error") or ""
    return "provider" if any(t in error for t in _PROVIDER_FAILURE_TEXT) else "model"


def empty_turn(run: dict) -> dict | None:
    """The first turn whose final reply had no lyrics, if any."""
    for turn in run.get("turns") or []:
        attempts = turn.get("attempts") or []
        if attempts and not attempts[-1].get("lines"):
            return turn
    return None


def split_provider_failures(runs: list[dict]) -> tuple[list[dict], list[dict]]:
    """(runs that count, songs the provider failed). The second are left out of every ranking."""
    keep = [r for r in runs if failure_kind(r) != "provider"]
    return keep, [r for r in runs if failure_kind(r) == "provider"]


def _provider_warning(dropped: list[dict]) -> str:
    return (f"Left out {len(dropped)} song(s) the provider failed (not the model): "
            + ", ".join(r["id"] for r in dropped) + ". Rerun them to fill the gap.")


def group_key(run: dict) -> tuple:
    c = run["config"]
    template = json.dumps(asdict(result_spec(run)), sort_keys=True)
    # Compare what the singers were told, not the scenario's id or path.
    sc = run["scenario_snapshot"]
    scenario = json.dumps({"text": sc["text"], "per_singer": sc["per_singer"]}, sort_keys=True)
    reference = (run.get("reference_lyrics") or {}).get("sha256")
    # Compare the actual supplied chorus, not its path or preset name.
    supplied = tuple((k, tuple(p["lines"])) for k, p in sorted(run["parts"].items())
                     if p.get("author") in ("fixed", "original"))
    strict = c["track"] == "strict"
    # Retries and gates only shape strict songs.
    retries = c.get("max_retries", 3) if strict else None
    gates = tuple(sorted(c.get("gates") or GATES)) if strict else None
    evaluation_version = run.get("scoring_version", 1)
    # Retry feedback followed the rules a strict run was written under, whatever it's rescored with.
    generation_version = run.get("generation_scoring_version", evaluation_version) if strict else None
    return (template, scenario, c["names"], c["chorus"], c["track"], c.get("guidance", "full"),
            reference, supplied, c.get("tolerance", 0), retries, gates,
            c.get("temperature"), c.get("effort"), evaluation_version, generation_version,
            c.get("rhythm", "none"), run.get("history", "full"), run.get("prompt_version", 1))


def singer_weights(run: dict) -> dict[str, float]:
    """Each model's share of the generated lines as performed (repeats count); sums to 1."""
    spec = result_spec(run)
    cfg = run["config"]
    models = cfg["models"]
    counts: dict[str, int] = defaultdict(int)
    for key in spec.performance_order:
        sec = spec.sections[key]
        author = (run["parts"].get(key) or {}).get("author")
        if author in ("fixed", "original"):
            continue
        if author is None:  # never written (a failed run): use the template's assignment
            if sec.is_chorus:
                c = str(cfg.get("chorus", ""))
                author = int(c) if c.isdigit() else None
            else:
                author = list(sec.trade) if sec.is_trade else sec.singer
        if isinstance(author, list):
            singers = author
        elif isinstance(author, int):
            singers = [author] * len(sec.lines)
        else:
            continue
        for s in singers:
            if isinstance(s, int) and 1 <= s <= len(models):
                counts[models[s - 1]] += 1
    total = sum(counts.values())
    if not total:
        for m in models:
            counts[m] += 1
        total = len(models)
    return {m: n / total for m, n in counts.items()}


def expected_turns(run: dict) -> dict[str, int]:
    """How many writing turns each singer gets in a finished song (a trade is one turn per line)."""
    out: dict[str, int] = defaultdict(int)
    for part in run["parts"].values():
        author = part.get("author")
        if isinstance(author, list):
            for s in author:
                out[str(s)] += 1
        elif isinstance(author, int):
            out[str(author)] += 1
    return out


def gate_stats(runs: list[dict]) -> list[dict]:
    """Per spec, model, track, and guidance: adherence, first-try pass, retries (no judge needed)."""
    acc: dict[tuple, dict] = defaultdict(lambda: {"adherence": [], "turns": 0, "first": 0,
                                                    "final": 0, "retries": 0, "songs": 0,
                                                    "failed": 0, "judge": [], "output": 0,
                                                    "reasoning": 0, "calls": 0, "unreported": 0})
    runs, _ = split_provider_failures(runs)
    for r in runs:
        cfg = r["config"]
        spec = r.get("spec") or cfg.get("spec")
        slots: dict[str, list[str]] = defaultdict(list)
        for s, b in r["scores"]["by_singer"].items():
            slots[b["model"]].append(s)
        overall = (r.get("judge") or {}).get("scores", {}).get("overall")
        # A failed song's unwritten turns count as turns that didn't pass.
        expected = expected_turns(r) if failure_kind(r) else {}
        for model, singers in slots.items():
            a = acc[(spec, model, cfg["track"], cfg.get("guidance", "full"), cfg.get("rhythm", "none"))]
            a["songs"] += 1
            a["failed"] += failure_kind(r) is not None
            for s in singers:
                b = r["scores"]["by_singer"][s]
                if b["adherence"] is not None:
                    a["adherence"].append(b["adherence"])
                turns = [t for t in r["turns"] if str(t["singer"]) == s]
                a["turns"] += max(len(turns), expected.get(s, 0))
                a["first"] += sum(t["first_try_pass"] for t in turns)
                a["final"] += sum(t["final_pass"] for t in turns)
                a["retries"] += sum(t["retries"] for t in turns)
                for attempt in (x for t in turns for x in t.get("attempts") or []):
                    a["calls"] += 1
                    a["output"] += (attempt.get("tokens") or [0, 0])[1]
                    if attempt.get("reasoning_tokens") is None:
                        a["unreported"] += 1
                    else:
                        a["reasoning"] += attempt["reasoning_tokens"]
            if overall is not None:
                a["judge"].append(overall)
    rows = []
    for (spec, model, track, guidance, rhythm), a in sorted(acc.items(), key=lambda kv: tuple(map(str, kv[0]))):
        rows.append({
            "spec": spec, "model": model, "track": track, "guidance": guidance, "rhythm": rhythm,
            "songs": a["songs"], "failed": a["failed"],
            "adherence": _mean(a["adherence"]),
            "first_try_pass": a["first"] / a["turns"] if a["turns"] else None,
            "final_pass": a["final"] / a["turns"] if a["turns"] else None,
            "retries_per_song": a["retries"] / a["songs"] if a["songs"] else None,
            # Output tokens include reasoning. Reasoning is shown only when every call reported
            # it, so a partial count never passes for the whole.
            "output_tokens_per_song": a["output"] / a["songs"] if a["calls"] else None,
            "reasoning_tokens_per_song": (a["reasoning"] / a["songs"]
                                          if a["calls"] and not a["unreported"] else None),
            "judge_overall": _mean(a["judge"]),
        })
    return rows


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def _softplus(d: float) -> float:
    return max(d, 0.0) + math.log1p(math.exp(-abs(d)))


def _cholesky_solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    low = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            v = a[i][j] - sum(low[i][k] * low[j][k] for k in range(j))
            low[i][j] = math.sqrt(v) if i == j else v / low[j][j]
    z = [0.0] * n
    for i in range(n):
        z[i] = (b[i] - sum(low[i][k] * z[k] for k in range(i))) / low[i][i]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (z[i] - sum(low[k][i] * x[k] for k in range(i + 1, n))) / low[i][i]
    return x


def fit_additive_bt(comparisons: list[tuple[dict[str, float], dict[str, float], float]],
                    weights: list[float] | None = None, prior_sd: float = 1.0) -> dict[str, float]:
    """MAP Bradley-Terry where a song's strength is sum(weight * model strength).

    Each comparison is (credit in song A, credit in song B, score for A in [0, 1]), where credit
    maps a model to its share of the song. `weights` counts each comparison that many times.
    Strengths get a N(0, prior_sd^2) prior, which keeps a perfectly separated pair finite, and
    are solved with Newton's method, so the result doesn't depend on an iteration budget.
    Returned strengths are centered to mean 0.
    """
    weights = weights if weights is not None else [1.0] * len(comparisons)
    rows = []  # (sparse difference vector, score for A, weight)
    for (wa, wb, y), c in zip(comparisons, weights):
        if c <= 0:
            continue
        x = {m: wa.get(m, 0.0) - wb.get(m, 0.0) for m in {*wa, *wb}}
        x = {m: v for m, v in x.items() if v}
        if x:
            rows.append((x, y, c))
    models = sorted({m for x, _, _ in rows for m in x})
    idx = {m: i for i, m in enumerate(models)}
    n = len(models)
    if not n:
        return {}
    prec = 1 / prior_sd ** 2
    rows = [([(idx[m], v) for m, v in x.items()], y, c) for x, y, c in rows]

    def objective(t: list[float]) -> float:
        total = -0.5 * prec * sum(v * v for v in t)
        for x, y, c in rows:
            d = sum(v * t[i] for i, v in x)
            total += c * (y * d - _softplus(d))
        return total

    theta = [0.0] * n
    f = objective(theta)
    for _ in range(100):
        grad = [-prec * v for v in theta]
        hess = [[0.0] * n for _ in range(n)]
        for i in range(n):
            hess[i][i] = prec
        for x, y, c in rows:
            d = sum(v * theta[i] for i, v in x)
            p = 1 / (1 + math.exp(-d)) if d >= 0 else math.exp(d) / (1 + math.exp(d))
            for i, v in x:
                grad[i] += c * (y - p) * v
                for j, u in x:
                    hess[i][j] += c * p * (1 - p) * v * u
        step = _cholesky_solve(hess, grad)
        scale = 1.0
        while scale > 1e-12:
            new = [t + scale * s for t, s in zip(theta, step)]
            f_new = objective(new)
            if f_new >= f - 1e-12:
                break
            scale /= 2
        else:
            break
        theta, f = new, f_new
        if max(abs(scale * s) for s in step) < 1e-9:
            break
    mean = sum(theta) / n
    return {m: theta[idx[m]] - mean for m in models}


def to_elo(s: float) -> float:
    return 1000 + s * 400 / math.log(10)


def _percentile(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    pos = q * (len(xs) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def _wkey(w: dict[str, float]) -> tuple:
    return tuple(sorted((m, round(v, 6)) for m, v in w.items() if round(v, 6)))


def _balanced(cands: list[tuple[int, int]], k: int | None, counts: dict[int, int]) -> list:
    """Greedily take pairs whose two runs have the fewest pairs so far; ties keep shuffle order."""
    if k is None or k >= len(cands):
        for i, j in cands:
            counts[i] += 1
            counts[j] += 1
        return list(cands)
    heap = [(counts[i] + counts[j], n, i, j) for n, (i, j) in enumerate(cands)]
    heapq.heapify(heap)
    chosen = []
    while heap and len(chosen) < k:
        cost, n, i, j = heapq.heappop(heap)
        if cost != counts[i] + counts[j]:  # counts only grow, so refresh and retry
            heapq.heappush(heap, (counts[i] + counts[j], n, i, j))
            continue
        chosen.append((i, j))
        counts[i] += 1
        counts[j] += 1
    return chosen


def _score(rec: dict) -> float:
    """A judgment's score for its song a, from its votes under the current rule when it has them."""
    votes = rec.get("votes") or []
    if len(votes) == 2 and all(v in ("a", "b", "tie") for v in votes):
        return score_from_votes(votes)
    return rec["score_a"]  # forfeits and records without both votes


def _consistent(rec: dict) -> bool | None:
    if rec.get("status") == "unresolved":
        return None
    if rec.get("consistent") is not None:
        return bool(rec["consistent"])
    votes = rec.get("votes") or []
    return len(set(votes)) == 1 if votes else None


def panel_for(judges: list[str], a: dict, b: dict) -> tuple[list[str], bool]:
    """The judges allowed to compare two songs, and whether any had to be kept despite a conflict.

    A judge sits out a pair when it shares a family with a singer in either song. When every
    judge on the panel conflicts, all of them judge it, so the pair still counts.
    """
    if len(judges) == 1:
        return judges, False
    fams = {family(m) for r in (a, b) for m in r["config"]["models"]}
    free = [j for j in judges if family(j) not in fams]
    return (free, False) if free else (judges, True)


def capped(panel: list[str], k: int | None, a_id: str, b_id: str) -> list[str]:
    """At most `k` of a pair's eligible judges, picked by a hash of the pair and judge names.

    The pick depends on nothing else, so a schedule that grows later, or reruns in another
    order, keeps each pair's judges and its cached verdicts. Over many pairs each eligible
    judge is picked about equally often.
    """
    if k is None or len(panel) <= k:
        return panel
    ids = "|".join(sorted((a_id, b_id)))
    ranked = sorted(panel, key=lambda j: hashlib.sha256(f"{ids}|{j}".encode()).hexdigest())
    return [j for j in panel if j in ranked[:k]]


def adherence_by_model(runs: list[dict]) -> dict[str, float]:
    """Each model's mean automated adherence over the runs it sang in; missing lines count as 0."""
    acc: dict[str, list[float]] = defaultdict(list)
    for r in runs:
        for b in r["scores"]["by_singer"].values():
            if b.get("adherence") is not None:
                acc[b["model"]].append(b["adherence"])
    return {m: _mean(v) for m, v in acc.items()}


def meter_by_model(runs: list[dict]) -> dict[str, float]:
    """Deprecated compatibility alias: this returns composite adherence, NOT meter."""
    return adherence_by_model(runs)


def diagnostics_by_model(runs: list[dict]) -> dict:
    """Pool counts over expected generated slots; legacy diagnostics stay unavailable."""
    acc = {}
    for run in runs:
        for singer in run["scores"]["by_singer"].values():
            model = singer["model"]
            a = acc.setdefault(model, {"available_singer_runs": 0, "missing_singer_runs": 0,
                                      "expected_lines": 0, "missing": 0, "copy_checked": 0,
                                      "copied": 0, "guessed_pronunciation": 0,
                                      **{key: {"passed": 0, "total": 0} for key in RATE_METRICS}})
            metrics = singer.get("metrics") or {}
            if metrics.get("version") != METRICS_VERSION:
                a["missing_singer_runs"] += 1
                continue
            a["available_singer_runs"] += 1
            for key in ("expected_lines", "missing", "copy_checked", "copied", "guessed_pronunciation"):
                a[key] += metrics[key]
            for key in RATE_METRICS:
                for count in ("passed", "total"):
                    a[key][count] += metrics[key][count]
    rate = lambda a, n, d: n / d if d and not a["missing_singer_runs"] else None
    for a in acc.values():
        # Never display a partial subset as the whole model's metric.
        for key in RATE_METRICS:
            a[key]["rate"] = rate(a, a[key]["passed"], a[key]["total"])
        # The fit rates don't penalize copying, so its rate sits beside them.
        a["copy_rate"] = rate(a, a["copied"], a["copy_checked"])
    return acc


def leaderboard(runs: list[dict], client, judge_model: str | list[str], cache_path: Path,
                max_pairs: int | None = 200, seed: int = 0, mix: bool = False,
                log=None, bootstrap: int = 200, prior_sd: float = 1.0,
                pairs: list[tuple[str, str]] | None = None, cached_only: bool = False,
                max_judges: int | None = None,
                keep_pairs: list[tuple[str, str]] | None = None,
                keep_judges: dict[str, list[str]] | None = None,
                second_judge_share: float = 0.0, sensitivity: bool = False,
                held_out_panel: bool = False, include_check_notes: bool = True) -> dict:
    """Rank models from pairwise judgments within groups of identical settings.

    `judge_model` is one judge, or a panel. With a panel, each pair is judged by the members that
    share no family with its singers, and the pair's score is their average. `max_judges` caps
    how many of those judge each pair (see `capped`).
    `pairs` fixes the schedule as run-id pairs (each within one group) instead of selecting one;
    use it for a schedule planned in stages. `keep_pairs` is an earlier stage's schedule to build
    on: those pairs stay, and balanced new pairs fill up to `max_pairs` in total, counting the kept
    ones, so adding songs or samples later never drops a paid judgment. The schedule used comes
    back as "schedule". With `cached_only`, nothing is judged: a judgment
    missing from the cache drops that judge from the pair, and a pair left with no judge is skipped.

    `keep_judges` maps pair keys ("id1|id2", sorted) to the judges an earlier stage gave them, so
    a pair keeps its judges when the panel changes; the judges used come back as "assignments".
    `second_judge_share` gives that share of the pairs one judge more than `max_judges`, spread
    over every group and family pairing (see `extra_judge_pairs`), so judges can be compared on
    the same pairs. `sensitivity` adds refits under other choices (see `sensitivity_checks`).
    """
    log = log or (lambda m: None)
    if max_judges is not None and max_judges < 1:
        raise ValueError("max_judges must be at least 1")
    if not 0 <= second_judge_share <= 1:
        raise ValueError("second_judge_share must be between 0 and 1")
    judges = [judge_model] if isinstance(judge_model, str) else list(dict.fromkeys(judge_model))
    if held_out_panel:
        if len(judges) != 2 or len({family(j) for j in judges}) != 2:
            raise ValueError("the held-out panel requires two judges from distinct families")
        writers = {family(m) for run in runs for m in run["config"]["models"]}
        if any(family(j) in writers for j in judges):
            raise ValueError("the held-out judges must come from outside the writer families")
        if max_judges is not None or second_judge_share:
            raise ValueError("the held-out panel assigns the first judge to all pairs and the second to 25%")
        max_judges, second_judge_share = 1, 0.25
    judge_settings = _client_judge_settings(client)
    cache: dict[tuple, dict] = {}
    if cache_path.exists():
        for line in cache_path.read_text().splitlines():
            if not line.strip():
                continue
            try:
                c = json.loads(line)
            except json.JSONDecodeError:
                continue
            # Older rows have no input hashes, so there's no telling what they judged.
            if (isinstance(c, dict) and c.get("judge_version") == JUDGE_VERSION
                    and all(isinstance(c.get(k), str) for k in ("judge", "a", "b"))
                    and all(_is_sha256(c.get(k)) for k in ("a_input_sha256", "b_input_sha256"))):
                cache[_ckey(c["judge"], c["a"], c["b"],
                            c["a_input_sha256"], c["b_input_sha256"],
                            _row_judge_settings(c))] = c

    warnings: list[str] = []
    runs, dropped = split_provider_failures(runs)
    if dropped:
        warnings.append(_provider_warning(dropped))
    groups: dict[tuple, list[int]] = defaultdict(list)
    for i, r in enumerate(runs):
        groups[("all",) if mix else group_key(r)].append(i)
    empty = [r["id"] for r in runs if not r.get("failed") and empty_turn(r)]
    if empty:
        warnings.append(f"{len(empty)} song(s) finished with a reply that had no lyrics, so they "
                        "count as model failures and forfeit their pairs: " + ", ".join(empty) + ".")
    weights = [singer_weights(r) for r in runs]
    wkeys = [_wkey(w) for w in weights]
    failed = [failure_kind(r) is not None for r in runs]

    candidates, same = [], 0
    for idxs in groups.values():
        for i, j in itertools.combinations(idxs, 2):
            if wkeys[i] != wkeys[j]:  # identical credit on both sides carries no ranking information
                candidates.append((i, j))
            else:
                same += 1
    single = sum(len(v) == 1 for v in groups.values())
    if single:
        warnings.append(f"{single} of {len(groups)} groups have a single run, so there is nothing "
                        f"to compare; runs only compare within a group of identical settings.")
    if not candidates and same:
        warnings.append("No informative pairs: every pair of songs in a group has the same models "
                        "with the same share of lines (for example A x B against B x A with a "
                        "supplied chorus), so no comparison says which model is better. Add a third "
                        "model, or use --include-self so single-model songs face mixed ones.")
    elif not candidates and not single:
        warnings.append("No pairs to compare.")
    elif all(set(weights[i]) == set(weights[j]) for i, j in candidates):
        warnings.append("Every compared pair has the same models, differing only in who wrote "
                        "which part (A x B against B x A), so the ranking rests on that alone and "
                        "any advantage of a singer slot leaks into it. Add a third model, or use "
                        "--include-self.")
    all_models = sorted({m for r in runs for m in r["config"]["models"]})
    if len(judges) == 1:
        overlap = [m for m in all_models if family(m) == family(judges[0])]
        if overlap:
            warnings.append(f"Judge {judges[0]} shares a family with {', '.join(overlap)}; "
                            f"its rankings may favor those models.")

    rng = random.Random(seed)
    rng.shuffle(candidates)
    counts: dict[int, int] = defaultdict(int)
    if pairs is not None:
        index = {r["id"]: i for i, r in enumerate(runs)}
        group_of = {i: g for g, idxs in groups.items() for i in idxs}
        chosen = [(index[a], index[b]) for a, b in pairs]
        if any(group_of[i] != group_of[j] for i, j in chosen):
            raise ValueError("a scheduled pair crosses groups of different settings")
        pairs = chosen
    else:
        kept = []
        if keep_pairs:
            index = {r["id"]: i for i, r in enumerate(runs)}
            group_of = {i: g for g, idxs in groups.items() for i in idxs}
            known = {frozenset(c) for c in candidates}
            missing = 0
            for a_id, b_id in keep_pairs:
                if a_id not in index or b_id not in index:
                    missing += 1
                    continue
                i, j = index[a_id], index[b_id]
                if group_of[i] != group_of[j]:
                    raise ValueError("a kept pair crosses groups of different settings")
                if frozenset((i, j)) in known and (i, j) not in kept and (j, i) not in kept:
                    kept.append((i, j))
                    counts[i] += 1
                    counts[j] += 1
            if missing:
                warnings.append(f"{missing} kept pairs name runs that aren't loaded, so they were dropped.")
            if max_pairs is not None and len(kept) > max_pairs:
                warnings.append(f"Kept all {len(kept)} earlier pairs, more than --max-pairs {max_pairs}.")
        taken = {frozenset(p) for p in kept}
        fresh = [c for c in candidates if frozenset(c) not in taken]
        room = None if max_pairs is None else max(0, max_pairs - len(kept))
        # Select without observing outcomes or cache availability. Prioritizing free
        # forfeits gives failed runs far more opponents than successful runs.
        pairs = kept + _balanced(fresh, room, counts)
    # Judge each group's pairs together: they share a judging setup, which providers cache
    # for only minutes. Judgments are independent, so the order changes nothing else.
    group_order = {i: n for n, idxs in enumerate(groups.values()) for i in idxs}
    pairs = sorted(pairs, key=lambda p: group_order.get(p[0], 0))
    extra = (extra_judge_pairs([(runs[i], runs[j], group_order.get(i, 0)) for i, j in pairs],
                               second_judge_share)
             if not held_out_panel and max_judges is not None and second_judge_share else set())
    if held_out_panel:
        keys = {pair_key(runs[i]["id"], runs[j]["id"]) for i, j in pairs}
        saved = {k: panel for k, panel in (keep_judges or {}).items() if k in keys}
        if any(panel not in (judges[:1], judges) for panel in saved.values()):
            raise ValueError("saved assignments conflict with the held-out panel")
        remaining = max(0, round(len(keys) * second_judge_share) -
                        sum(panel == judges for panel in saved.values()))
        fresh_keys = sorted(keys - saved.keys(), key=lambda k: (_unit_hash("second|" + k), k))
        extra = set(fresh_keys[:remaining])
    assignments: dict[str, list[str]] = {}
    pair_recs = []  # per fitted pair: [(judge, score for a, consistent)]

    comparisons, records, pair_idx = [], [], []
    conflicted, shared, agreed, skipped = 0, 0, 0, 0
    sole: dict[tuple, int] = defaultdict(int)  # (writer families, judge) -> pairs only it may judge
    new_records = []
    disabled_judges = set()
    scheduled_by_judge = defaultdict(int)
    unattempted_by_judge = defaultdict(int)
    missing_by_judge = defaultdict(int)
    input_hashes: dict[tuple, str] = {}  # (run index, pair models) -> hash of what the judge sees
    with cache_path.open("a") as fh:
        for n, (i, j) in enumerate(pairs, 1):
            a, b = runs[i], runs[j]
            if failed[i] or failed[j]:
                score = 0.5 if failed[i] and failed[j] else 0.0 if failed[i] else 1.0
                recs = [{"a": a["id"], "b": b["id"],
                         "winner": "a" if score > 0.5 else "b" if score < 0.5 else "tie",
                         "score_a": score, "votes": [], "judge": "forfeit",
                         "judge_version": JUDGE_VERSION, "consistent": True}]
            else:
                for idx in (i, j):
                    hk = (idx, pair_models(a, b))
                    if hk not in input_hashes:
                        input_hashes[hk] = _judge_input_hash(
                            runs[idx], hk[1], verbatim=held_out_panel,
                            include_check_notes=include_check_notes,
                        )
                panel, forced = panel_for(judges, a, b)
                if len(judges) > 1 and not forced and len(panel) == 1:
                    sole[(_family_pairing(a, b), panel[0])] += 1
                pkey = pair_key(a["id"], b["id"])
                kept_panel = [j for j in (keep_judges or {}).get(pkey, []) if j in judges]
                if kept_panel:
                    panel = kept_panel
                elif held_out_panel:
                    panel = judges if pkey in extra else judges[:1]
                else:
                    k = None if max_judges is None else max_judges + (pkey in extra)
                    panel = capped(panel, k, a["id"], b["id"])
                assignments[pkey] = list(panel)
                conflicted += forced
                recs = []
                for judge in panel:
                    scheduled_by_judge[judge] += 1
                    pm = pair_models(a, b)
                    key = _ckey(judge, a["id"], b["id"], input_hashes[(i, pm)], input_hashes[(j, pm)],
                                judge_settings)
                    if key in cache and (cached_only or cache[key].get("status") != "unresolved"):
                        rec = cache[key]
                    elif cached_only:
                        missing_by_judge[judge] += 1
                        continue
                    elif judge in disabled_judges:
                        unattempted_by_judge[judge] += 1
                        continue
                    else:
                        log(f"  judging pair {n}/{len(pairs)} with {judge}")
                        kw = {}
                        if held_out_panel:
                            kw["verbatim"] = True
                        if not include_check_notes:
                            kw["include_check_notes"] = False
                        rec = pairwise(a, b, client, judge, **kw)
                        rec.setdefault("judge_version", JUDGE_VERSION)
                        rec["a_input_sha256"] = input_hashes[(i, pm)]
                        rec["b_input_sha256"] = input_hashes[(j, pm)]
                        rec["judge_settings"] = {
                            "temperature": judge_settings[0],
                            "effort": judge_settings[1],
                            "seed": judge_settings[2],
                        }
                        fh.write(json.dumps(rec) + "\n")
                        fh.flush()
                        cache[key] = rec
                        new_records.append(rec)
                        if any(r.get("error_kind") == "api" for r in rec.get("responses", [])):
                            disabled_judges.add(judge)
                            warnings.append(f"Stopped new calls to {judge} after an API error; "
                                            "remaining judgments without resolved cache entries are unattempted. "
                                            "Check the saved error before retrying.")
                    recs.append(rec)
            records.extend(recs)
            recs = [r for r in recs if r.get("status") != "unresolved"]
            if not recs:
                skipped += 1
                continue
            ys = [_score(r) if r["a"] == a["id"] else 1 - _score(r) for r in recs]
            pair_recs.append([(r.get("judge"), y, _consistent(r)) for r, y in zip(recs, ys)])
            if len(ys) > 1:
                shared += 1
                agreed += len(set(ys)) == 1
            comparisons.append((weights[i], weights[j], sum(ys) / len(ys)))
            pair_idx.append((i, j))
    if skipped:
        warnings.append(f"{skipped} scheduled pairs had no resolved judgment and were left out of the fit.")
    unresolved = sum(r.get("status") == "unresolved" for r in records)
    if unresolved:
        warnings.append(f"{unresolved} judge-pair judgments remain unresolved; a normal run "
                        "(without cached_only) retries them. "
                        "Other resolved panel votes still count.")
    if conflicted:
        warnings.append(f"{conflicted} pairs had no judge outside their singers' families, so the "
                        f"whole panel judged them.")
    sole_judge_pairs = [{"families": list(fams), "judge": judge, "pairs": n}
                        for (fams, judge), n in sorted(sole.items())]
    if sole_judge_pairs:
        listed = "; ".join(f"{' vs '.join(s['families'])}: {s['judge']} on {s['pairs']}"
                           for s in sole_judge_pairs)
        warnings.append(f"The family exclusion leaves one eligible judge for "
                        f"{sum(s['pairs'] for s in sole_judge_pairs)} pairs ({listed}), so on those "
                        f"matchups that judge's taste can't be told apart from the models'. Add a "
                        f"judge from another family to the panel.")

    strengths = fit_additive_bt(comparisons, prior_sd=prior_sd) if comparisons else {}
    bands, adjacent = _bootstrap(runs, groups, comparisons, pair_idx, strengths, bootstrap, seed,
                                 prior_sd, weights)
    _, resampling = resample_units(runs, groups, weights)
    if bands and resampling["fixed"]:
        warnings.append(f"{resampling['fixed']} song(s) are the only one their lineup wrote, so "
                        f"the intervals can't show how much those models vary from song to song.")

    credit: dict[str, list[float]] = defaultdict(list)
    for wa, wb, y in comparisons:
        for m in {*wa, *wb}:
            da, db = round(wa.get(m, 0.0), 6), round(wb.get(m, 0.0), 6)
            if da != db:  # a model on both sides equally is no evidence for or against itself
                credit[m].append(y if da > db else 1 - y)
    adherence = adherence_by_model(runs)
    diagnostics = diagnostics_by_model(runs)
    if any(m["missing_singer_runs"] for m in diagnostics.values()):
        warnings.append("Component metrics unavailable for legacy runs; rescore preserved copies to populate them.")
    table = sorted(
        ({"model": m, "elo": round(to_elo(v)),
          "elo_lo": round(to_elo(bands[m][0])) if m in bands else None,
          "elo_hi": round(to_elo(bands[m][1])) if m in bands else None,
          "games": len(credit[m]), "win_rate": _mean(credit[m]), "adherence": adherence.get(m),
          "meter": adherence.get(m),  # deprecated JSON alias; never used by the CLI
          "metrics": diagnostics.get(m),
          "strength": v}
         for m, v in strengths.items()),
        key=lambda r: -r["elo"])
    judged = [c for r in records if r.get("judge") != "forfeit" and (c := _consistent(r)) is not None]
    by_judge = {}
    for judge in judges:
        rows = [r for r in records if r.get("judge") == judge]
        valid = [r for r in rows if r.get("status") != "unresolved"]
        consistency = [c for r in valid if (c := _consistent(r)) is not None]
        # Votes are saved in the order judged: song a shown first, then song b shown first.
        to_first = sum(r.get("votes") == ["a", "b"] for r in valid)
        to_second = sum(r.get("votes") == ["b", "a"] for r in valid)
        if _lopsided(to_first, to_second):
            side = "first" if to_first > to_second else "second"
            warnings.append(f"{judge} reversed its verdict with the order on {to_first + to_second} "
                            f"pairs and picked the {side}-shown song both times on "
                            f"{max(to_first, to_second)} of them, so it leans on presentation order. "
                            f"Those pairs count as ties; compare the ranking without this judge "
                            f"(--sensitivity).")
        by_judge[judge] = {
            "scheduled": scheduled_by_judge[judge],
            "unattempted": unattempted_by_judge[judge], "missing_cached": missing_by_judge[judge],
            "judgments": len(rows), "resolved": len(valid), "unresolved": len(rows) - len(valid),
            "ties": sum(r.get("votes") == ["tie", "tie"] for r in valid),
            "order_flips": sum(not c for c in consistency),
            "flips_to_first_shown": to_first, "flips_to_second_shown": to_second,
            "flip_rate": sum(not c for c in consistency) / len(consistency) if consistency else None,
        }
    counts_per_pair = [len(js) for js in assignments.values()]
    assigned_judges_per_pair = (
        {"min": min(counts_per_pair), "max": max(counts_per_pair),
         "mean": round(sum(counts_per_pair) / len(counts_per_pair), 3),
         "counts": {str(k): counts_per_pair.count(k) for k in sorted(set(counts_per_pair))}}
        if counts_per_pair else None
    )
    panel_source = "schedule" if (keep_judges and assignments and all(k in keep_judges for k in assignments)) else "policy"
    return {"metrics_version": METRICS_VERSION,
            "meter_deprecated_alias": "adherence",
            "judge": judges[0] if len(judges) == 1 else "panel: " + ", ".join(judges),
            "judges": judges, "pairs": len(comparisons), "table": table, "records": records,
            "scheduled_pairs": len(pairs), "skipped_pairs": skipped,
            "schedule": [[runs[i]["id"], runs[j]["id"]] for i, j in pairs],
            "unresolved_judgments": unresolved, "by_judge": by_judge,
            "new_judging_cost": {
                "known_cost": sum(r.get("known_cost", 0) for r in new_records),
                "missing_cost_calls": sum(r.get("missing_cost_calls", 0) for r in new_records),
            },
            "flip_rate": (sum(not c for c in judged) / len(judged)) if judged else None,
            "judge_agreement": agreed / shared if shared else None,
            "judge_pairs": judge_pair_agreement(pair_recs),
            "sole_judge_pairs": sole_judge_pairs,
            "assignments": assignments,
            "adjacent": adjacent,
            "analysis": {"judges": judges, "held_out_panel": held_out_panel,
                         "panel_source": panel_source,
                         "max_judges": max_judges,
                         "second_judge_share": second_judge_share,
                         "assigned_judges_per_pair": assigned_judges_per_pair,
                         "include_check_notes": include_check_notes,
                         "judge_temperature": judge_settings[0],
                         "judge_effort": judge_settings[1],
                         "judge_seed": judge_settings[2],
                         "prior_sd": prior_sd,
                         "bootstrap": bootstrap, "seed": seed, "resampled_songs": resampling,
                         "judge_version": JUDGE_VERSION,
                         "metrics_version": METRICS_VERSION},
            "sensitivity": (sensitivity_checks(runs, comparisons, pair_idx, pair_recs, prior_sd,
                                               judges) if sensitivity and comparisons else None),
            "warnings": warnings,
            "forfeits": sum(r.get("judge") == "forfeit" for r in records),
            "provider_failures": [r["id"] for r in dropped]}


def resample_units(runs, groups, weights) -> tuple[list[list[int]], dict[str, int]]:
    """The sets of songs a bootstrap draw resamples among, and how many songs fall in each kind.

    Songs with the same models in the same group are repeats of one configuration, so they
    stand in for each other ("within_cell"). A song with no repeat can't be resampled that way,
    and leaving it fixed would treat the one song a model happened to write as the only one it
    could have. So a lineup's unrepeated songs are pooled across groups and resampled among
    themselves ("across_groups"): the interval then also carries how much that lineup varies
    from one template or scenario to the next. A lineup with a single song overall stays as it
    is ("fixed"), and its interval understates the spread.
    """
    units, lone = [], defaultdict(list)
    kinds = {"within_cell": 0, "across_groups": 0, "fixed": 0}
    for g in groups.values():
        for idxs in _cells(g, weights).values():
            if len(idxs) > 1:
                units.append(idxs)
                kinds["within_cell"] += len(idxs)
            else:
                lone[tuple(runs[idxs[0]]["config"]["models"])].append(idxs[0])
    for idxs in lone.values():
        units.append(idxs)
        kinds["across_groups" if len(idxs) > 1 else "fixed"] += len(idxs)
    return units, kinds


def _bootstrap(runs, groups, comparisons, pair_idx, strengths, reps, seed, prior_sd, weights):
    """Percentile intervals for each model, and how often each model stays ahead of the next.

    When songs can be resampled (repeats within a cell, or unrepeated songs pooled across
    groups), each draw uses a song-level dyadic (pigeonhole) bootstrap: songs are redrawn
    with replacement and each pair gets weight counts[i] * counts[j], without stacking a
    second independent pair-resampling layer on top. When every lineup has only one fixed
    song overall, draws fall back to resampling pairs instead. A model's percentiles use the
    draws in which at least one of its songs was compared. The intervals are rough: they hold
    the judges and the set of templates fixed and can't speak for other songs.
    """
    if not reps or not comparisons:
        return {}, []
    rng = random.Random(f"{seed}-bootstrap")
    cells, _ = resample_units(runs, groups, weights)
    compared = {i for pair in pair_idx for i in pair}
    resample_songs = any(len(idxs) > 1 and any(i in compared for i in idxs) for idxs in cells)
    draws: dict[str, list[float]] = defaultdict(list)
    fits = []
    for _ in range(reps):
        if resample_songs:
            counts: dict[int, int] = defaultdict(int)
            for idxs in cells:
                for i in rng.choices(idxs, k=len(idxs)):
                    counts[i] += 1
            w = [counts[i] * counts[j] for i, j in pair_idx]
        else:
            taken: dict[int, int] = defaultdict(int)
            for n in rng.choices(range(len(pair_idx)), k=len(pair_idx)):
                taken[n] += 1
            w = [taken[n] for n in range(len(pair_idx))]
        fit = fit_additive_bt(comparisons, w, prior_sd)
        # A model with no compared song in this draw has only the prior's mean, which says
        # nothing about its strength. Its interval uses the draws that saw it.
        seen = {m for (wa, wb, _), wt in zip(comparisons, w) if wt for m in (*wa, *wb)}
        fits.append((fit, seen))
        for m in strengths:
            if m in seen and m in fit:
                draws[m].append(fit[m])
    bands = {m: (_percentile(draws[m], 0.025), _percentile(draws[m], 0.975))
             for m in strengths if draws[m]}
    order = sorted(strengths, key=lambda m: -strengths[m])
    adjacent = []
    for hi, lo in zip(order, order[1:]):
        diffs = [f[hi] - f[lo] for f, seen in fits if hi in seen and lo in seen and hi in f and lo in f]
        if diffs:
            elo = lambda d: round(to_elo(d) - 1000)
            adjacent.append({"higher": hi, "lower": lo, "draws": len(diffs),
                             "ahead_share": sum(d > 0 for d in diffs) / len(diffs),
                             "elo_diff": elo(strengths[hi] - strengths[lo]),
                             "elo_diff_lo": elo(_percentile(diffs, 0.025)),
                             "elo_diff_hi": elo(_percentile(diffs, 0.975))})
    return bands, adjacent


def _cells(idxs: list[int], weights: list[dict[str, float]]) -> dict[tuple, list[int]]:
    out: dict[tuple, list[int]] = defaultdict(list)
    for i in idxs:
        out[_wkey(weights[i])].append(i)
    return out


def _family_pairing(a: dict, b: dict) -> tuple[str, str]:
    """The two songs' writer families, as a sorted pair of labels ("anthropic", "google+openai")."""
    fams = lambda r: "+".join(sorted({family(m) for m in r["config"]["models"]}))
    return tuple(sorted((fams(a), fams(b))))


def _lopsided(k: int, m: int, alpha: float = 0.01) -> bool:
    """Whether a k-to-m split would be this uneven by chance less than `alpha` of the time.

    An exact two-sided sign test. A judge with no position preference reverses toward the
    first-shown and the second-shown song equally often.
    """
    n = k + m
    if not n:
        return False
    tail = sum(math.comb(n, i) for i in range(max(k, m), n + 1)) / 2 ** n
    return min(1.0, 2 * tail) < alpha


def pair_key(a_id: str, b_id: str) -> str:
    return "|".join(sorted((a_id, b_id)))


def _unit_hash(text: str) -> float:
    return int(hashlib.sha256(text.encode()).hexdigest(), 16) / 2 ** 256


def extra_judge_pairs(items: list[tuple[dict, dict, object]], share: float) -> set[str]:
    """Pair keys to get one judge more: about `share` of the pairs, covering every group and
    every pairing of writer families at least once, so each judge can be compared with another
    on the same songs across the board.

    `items` are (song a, song b, group). The pick is by a hash of the pair, so it doesn't look at
    results; a kept schedule's `keep_judges` holds earlier picks fixed as the schedule grows.
    """
    if not share or not items:
        return set()
    fams = lambda r: tuple(sorted({family(m) for m in r["config"]["models"]}))
    ranked = sorted(((_unit_hash("second|" + pair_key(a["id"], b["id"])), pair_key(a["id"], b["id"]),
                      g, tuple(sorted((fams(a), fams(b))))) for a, b, g in items))
    chosen, covered = set(), set()
    for _, key, g, fp in ranked:  # lowest hash in each stratum
        for stratum in (("group", g), ("families", fp)):
            if stratum not in covered:
                covered.add(stratum)
                chosen.add(key)
    target = round(share * len(items))
    for _, key, _, _ in ranked:
        if len(chosen) >= target:
            break
        chosen.add(key)
    return chosen


def judge_pair_agreement(pair_recs: list[list[tuple]]) -> list[dict]:
    """For each two judges, how often they leaned the same way on the pairs both judged."""
    acc: dict[tuple, list] = defaultdict(list)
    side = lambda y: (y > 0.5) - (y < 0.5)
    for recs in pair_recs:
        real = sorted((j, y) for j, y, _ in recs if j != "forfeit")
        for (j1, y1), (j2, y2) in itertools.combinations(real, 2):
            acc[(j1, j2)].append((side(y1) == side(y2), abs(y1 - y2)))
    return [{"judges": list(k), "pairs": len(v), "agree": _mean([a for a, _ in v]),
             "mean_abs_diff": _mean([d for _, d in v])} for k, v in sorted(acc.items())]


def sensitivity_checks(runs, comparisons, pair_idx, pair_recs, prior_sd, judges) -> dict:
    """Refit under other reasonable choices, to show which parts of the ranking depend on them.

    Variants: a tighter and a looser prior; leaving out each judge; leaving out each song and
    each scenario; and leaving out verdicts that flipped when the order was swapped.
    """
    def ranked(comps, sd=prior_sd):
        fit = fit_additive_bt(comps, prior_sd=sd) if comps else {}
        order = sorted(fit, key=lambda m: -fit[m])
        return {"elo": {m: round(to_elo(fit[m])) for m in order},
                "rank": {m: n for n, m in enumerate(order, 1)}}

    def keep(pred_pair=lambda n: True, pred_rec=lambda j, c: True):
        out = []
        for n, ((wa, wb, _), recs) in enumerate(zip(comparisons, pair_recs)):
            if not pred_pair(n):
                continue
            ys = [y for j, y, c in recs if j == "forfeit" or pred_rec(j, c)]
            if ys:
                out.append((wa, wb, sum(ys) / len(ys)))
        return out

    song = lambda r: result_spec(r).title or result_spec(r).id
    scenario = lambda r: (r.get("scenario_snapshot") or {}).get("id") or "none"
    variants = [{"name": "as published", **ranked(comparisons)}]
    for sd in (0.5, 2.0):
        if sd != prior_sd:
            variants.append({"name": f"prior sd {sd:g}", **ranked(comparisons, sd)})
    used = sorted({j for recs in pair_recs for j, _, _ in recs if j != "forfeit"})
    if len(used) > 1:
        for judge in used:
            variants.append({"name": f"without judge {judge}",
                             **ranked(keep(pred_rec=lambda j, c, judge=judge: j != judge))})
    for label, of in (("song", song), ("scenario", scenario)):
        names = sorted({of(runs[i]) for i, _ in pair_idx})
        if len(names) > 1:
            for name in names:
                variants.append({"name": f"without {label} {name}", **ranked(keep(
                    pred_pair=lambda n, of=of, name=name: of(runs[pair_idx[n][0]]) != name))})
    variants.append({"name": "without order-flipped verdicts",
                     **ranked(keep(pred_rec=lambda j, c: c is not False))})
    models = variants[0]["rank"]
    rank_range = {m: [min(v["rank"][m] for v in variants if m in v["rank"]),
                      max(v["rank"][m] for v in variants if m in v["rank"])] for m in models}
    return {"variants": variants, "rank_range": rank_range}


def _judge_input_hash(run: dict, pair: tuple[str, ...] | None = None, verbatim: bool = False,
                      include_check_notes: bool = True) -> str:
    """A hash of what the judge sees, so rescoring a run or editing a prompt misses the cache.

    `pair` is the comparison's models: redaction depends on them, and a song whose text the
    pair doesn't change hashes the same as before.
    """
    return hashlib.sha256(
        json.dumps(judge_inputs(run, pair, verbatim, include_check_notes=include_check_notes),
                   ensure_ascii=False).encode()
    ).hexdigest()


def _is_sha256(value) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(c in "0123456789abcdef" for c in value))


def _client_judge_settings(client) -> tuple:
    return (getattr(client, "temperature", None),
            getattr(client, "effort", None),
            getattr(client, "seed", None))


def _row_judge_settings(row: dict) -> tuple:
    s = row.get("judge_settings") or {}
    return (s.get("temperature"), s.get("effort"), s.get("seed"))


def _ckey(judge: str, a: str, b: str, a_hash: str, b_hash: str,
          settings: tuple = (None, None, None)) -> tuple:
    x, y = sorted(((a, a_hash), (b, b_hash)))
    return judge, JUDGE_VERSION, x, y, settings
