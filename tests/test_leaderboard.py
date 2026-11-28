"""Leaderboard: the Bradley-Terry fit, credit weights, pair selection, forfeits, and stats."""

import copy
import json
import math
import random
from collections import defaultdict
from dataclasses import asdict

import pytest

from weird_ai_bench import leaderboard as lb
from weird_ai_bench.judge import JUDGE_VERSION
from weird_ai_bench.leaderboard import fit_additive_bt, gate_stats, group_key, leaderboard, singer_weights
from weird_ai_bench.llm import Completion, LLMError, ScriptedClient
from weird_ai_bench.orchestrate import RunConfig, Song, rescore
from weird_ai_bench.spec import load_spec

SPEC = asdict(load_spec("two_voices"))
SCENARIO = {"id": "s", "text": "a setup", "per_singer": {}}


def fake_run(rid, models, chorus=1, failed=None, **cfg):
    """A minimal two_voices run: `chorus` is the singer who wrote the chorus, or 'fixed'."""
    c = {"models": models, "names": "real", "chorus": str(chorus), "track": "strict",
         "guidance": "full", "spec": "two_voices", "personas": [None] * len(models), **cfg}
    parts = {"refrain": {"lines": ["We watch the light", "We walk back home"], "author": chorus},
             "opening": {"lines": ["The sky is bright"], "author": 1},
             "exchange": {"lines": ["You take the road", "I take the train"], "author": [1, 2]},
             "ending": {"lines": ["Now we walk back home"], "author": 2}}
    by_singer = {str(i + 1): {"model": m, "adherence": 1.0} for i, m in enumerate(models)}
    turns = [{"singer": i + 1, "first_try_pass": True, "final_pass": True, "retries": 0}
             for i in range(len(models))]
    run = {"version": 2, "id": rid, "spec": "two_voices", "spec_snapshot": SPEC,
           "scenario_snapshot": SCENARIO, "config": c, "parts": parts, "turns": turns,
           "reference_lyrics": None, "scores": {"by_singer": by_singer}}
    if failed:
        run["failed"] = {"error": failed, "section": "ending"}
    return run


def a_wins(monkeypatch):
    def fake(a, b, client, judge):
        return {"a": a["id"], "b": b["id"], "winner": "a", "score_a": 1.0, "votes": ["a", "a"],
                "judge": judge, "judge_version": JUDGE_VERSION}

    monkeypatch.setattr(lb, "pairwise", fake)


class Judge:
    """Always prefers the first song in whichever order it is shown."""

    def __init__(self, winner=1):
        self.calls = 0
        self.winner = winner

    def complete(self, model, messages, **kw):
        self.calls += 1
        return Completion(text=json.dumps({"winner": self.winner}), model=model, cost=0.0)


def grad(comps, theta, prior_sd=1.0):
    g = {m: -v / prior_sd ** 2 for m, v in theta.items()}
    for wa, wb, y in comps:
        d = sum(w * theta[m] for m, w in wa.items()) - sum(w * theta[m] for m, w in wb.items())
        p = 1 / (1 + math.exp(-d))
        for m, w in wa.items():
            g[m] += (y - p) * w
        for m, w in wb.items():
            g[m] -= (y - p) * w
    return g


def simulate(true, n, seed=1):
    rng = random.Random(seed)
    models = sorted(true)
    comps = []
    for _ in range(n):
        a, b = rng.sample(models, 2)
        p = 1 / (1 + math.exp(-(true[a] - true[b])))
        comps.append(({a: 1.0}, {b: 1.0}, 1.0 if rng.random() < p else 0.0))
    return comps


def test_newton_recovers_strengths_and_is_stationary():
    true = {"a": 1.0, "b": 0.0, "c": -1.0}
    comps = simulate(true, 6000)
    fit = fit_additive_bt(comps, prior_sd=10.0)
    assert sum(fit.values()) == pytest.approx(0, abs=1e-9)
    for m in true:
        assert fit[m] == pytest.approx(true[m], abs=0.15)
    g = grad(comps, fit, prior_sd=10.0)
    assert max(abs(v) for v in g.values()) < 1e-6


def test_fit_is_a_fixed_point_not_an_iteration_artifact():
    comps = simulate({"a": 0.5, "b": -0.5, "c": 0.0}, 50, seed=4)
    fit = fit_additive_bt(comps)
    assert max(abs(v) for v in grad(comps, fit).values()) < 1e-7
    assert fit_additive_bt(comps) == fit


def test_perfect_separation_is_finite_and_bounded_by_prior():
    comps = [({"a": 1.0}, {"b": 1.0}, 1.0)] * 20
    gap = fit_additive_bt(comps)
    assert math.isfinite(gap["a"]) and 0 < gap["a"] - gap["b"] < 6
    wide = fit_additive_bt(comps, prior_sd=3.0)
    assert wide["a"] - wide["b"] > gap["a"] - gap["b"]
    assert fit_additive_bt([]) == {}


def test_comparison_weights_count_like_repeats():
    comps = [({"a": 1.0}, {"b": 1.0}, 1.0), ({"a": 1.0}, {"b": 1.0}, 0.0),
             ({"a": 1.0}, {"c": 1.0}, 1.0)]
    repeated = fit_additive_bt(comps + comps[:1] * 2)
    weighted = fit_additive_bt(comps, weights=[3, 1, 1])
    for m in "abc":
        assert weighted[m] == pytest.approx(repeated[m], abs=1e-9)


def test_weights_follow_shares_not_slots():
    comps = [({"a": 0.75, "b": 0.25}, {"b": 1.0}, 1.0)] * 10
    fit = fit_additive_bt(comps)
    assert fit["a"] > fit["b"]
    # a's share is 0.75, so a fully separated win moves the gap by less than a solo win would.
    solo = fit_additive_bt([({"a": 1.0}, {"b": 1.0}, 1.0)] * 10)
    assert fit["a"] - fit["b"] > 0 and solo["a"] - solo["b"] > 0


def test_self_duet_weight_is_one():
    assert singer_weights(fake_run("r", ["a/x", "a/x"])) == {"a/x": 1.0}


def test_two_voices_weights_reflect_chorus_author_and_repeats():
    # Performance: opening(1), refrain x2 (2 lines each), exchange (1 each), ending(2).
    by1 = singer_weights(fake_run("r", ["a/x", "b/y"], chorus=1))
    assert by1 == {"a/x": 6 / 8, "b/y": 2 / 8}
    by2 = singer_weights(fake_run("r", ["a/x", "b/y"], chorus=2))
    assert by2 == {"a/x": 2 / 8, "b/y": 6 / 8}
    given = singer_weights(fake_run("r", ["a/x", "b/y"], chorus="fixed"))
    assert given == {"a/x": 0.5, "b/y": 0.5}


def test_weights_from_a_real_run():
    client = ScriptedClient(["<lyrics>We watch the light\nWe walk back home</lyrics>",
                             "<lyrics>The sky is bright</lyrics>", "<lyrics>You take the road</lyrics>",
                             "<lyrics>I take the train</lyrics>", "<lyrics>Now we walk back home</lyrics>"])
    run = Song(RunConfig(["a/x", "b/y"]), client).run()
    assert singer_weights(run) == {"a/x": 0.75, "b/y": 0.25}


def test_failed_run_weights_use_the_template_assignment():
    run = fake_run("r", ["a/x", "b/y"], chorus=1, failed="boom")
    run["parts"]["ending"] = {"lines": [], "author": None}
    run["parts"]["exchange"] = {"lines": [], "author": None}
    run["parts"]["refrain"] = {"lines": [], "author": None}
    assert singer_weights(run) == {"a/x": 6 / 8, "b/y": 2 / 8}


def test_nothing_generated_falls_back_to_equal_weights():
    run = fake_run("r", ["a/x", "b/y"], chorus="fixed")
    for k in ("opening", "exchange", "ending"):
        run["parts"][k]["author"] = "fixed"
    assert singer_weights(run) == {"a/x": 0.5, "b/y": 0.5}


def test_group_key_splits_settings_that_change_outcomes():
    base = fake_run("r", ["a/x", "b/y"])
    assert group_key(base) == group_key(fake_run("s", ["a/x", "b/y"]))
    for extra in ({"tolerance": 1}, {"max_retries": 1}, {"temperature": 0.7}, {"effort": "high"},
                  {"gates": ["structure"]}):
        assert group_key(base) != group_key(fake_run("s", ["a/x", "b/y"], **extra))
    # Retries and gates only matter to strict songs.
    free = fake_run("r", ["a/x", "b/y"], track="freeform")
    assert group_key(free) == group_key(fake_run("s", ["a/x", "b/y"], track="freeform", max_retries=1))
    old = fake_run("r", ["a/x", "b/y"])
    assert group_key(old) == group_key(fake_run("s", ["a/x", "b/y"], tolerance=0, max_retries=3))


@pytest.mark.parametrize("track", ["strict", "freeform"])
def test_group_key_keeps_evaluation_versions_separate(track):
    old = fake_run("r", ["a/x", "b/y"], track=track)
    assert group_key(old) == group_key(dict(old, scoring_version=1))
    assert group_key(old) != group_key(dict(old, scoring_version=4))
    # Even when generation was identical, current evaluation rules must match.
    assert group_key(dict(old, scoring_version=3, generation_scoring_version=3)) != group_key(
        dict(old, scoring_version=4, generation_scoring_version=3))


def test_group_key_preserves_strict_generation_rules_after_rescoring():
    old = dict(fake_run("r", ["a/x", "b/y"]), scoring_version=3)
    explicit = dict(old, generation_scoring_version=3)
    assert group_key(old) == group_key(explicit)
    rescored = dict(explicit, scoring_version=4)
    fresh = dict(rescored, generation_scoring_version=4)
    assert group_key(rescored) != group_key(fresh)
    # No retry feedback shapes freeform generation, so its historical rules are irrelevant.
    rescored["config"] = {**rescored["config"], "track": "freeform"}
    fresh["config"] = {**fresh["config"], "track": "freeform"}
    assert group_key(rescored) == group_key(fresh)


def test_win_rate_ignores_games_where_the_model_has_equal_credit(tmp_path, monkeypatch):
    a_wins(monkeypatch)

    def board(runs, name):
        out = leaderboard(runs, None, "j/judge", tmp_path / name, bootstrap=0)
        return {r["model"]: r for r in out["table"]}

    # c writes a quarter of both songs: no game, and nothing to rank c by.
    rows = board([fake_run("r1", ["a/x", "c/z"]), fake_run("r2", ["b/y", "c/z"])], "1")
    assert "c/z" not in rows
    assert rows["a/x"]["games"] == 1 and rows["a/x"]["win_rate"] == 1.0
    assert rows["b/y"]["win_rate"] == 0.0
    # A model on both sides is credited to the side where it writes more.
    rows = board([fake_run("r1", ["a/x", "c/z"]), fake_run("r2", ["c/z", "a/x"])], "2")
    assert rows["a/x"]["games"] == 1 and rows["a/x"]["win_rate"] == 1.0
    assert rows["c/z"]["games"] == 1 and rows["c/z"]["win_rate"] == 0.0
    rows = board([fake_run("r1", ["a/x", "a/x"]), fake_run("r2", ["a/x", "c/z"])], "3")
    assert rows["a/x"]["win_rate"] == 1.0 and rows["c/z"]["win_rate"] == 0.0
    # Equal shares of the generated lines: nothing to credit.
    rows = board([fake_run("r1", ["a/x", "c/z"], chorus="fixed"),
                  fake_run("r2", ["a/x", "b/y"], chorus="fixed")], "4")
    assert "a/x" not in rows and rows["c/z"]["games"] == 1


def test_two_model_permutations_with_equal_shares_warn(tmp_path):
    runs = [fake_run("r1", ["a/x", "b/y"], chorus="fixed"), fake_run("r2", ["b/y", "a/x"], chorus="fixed")]
    judge = Judge()
    out = leaderboard(runs, judge, "j/judge", tmp_path / "c.jsonl")
    assert out["table"] == [] and out["pairs"] == 0 and judge.calls == 0
    assert any("No informative pairs" in w and "--include-self" in w for w in out["warnings"])


def test_single_run_groups_and_same_family_judge_warn(tmp_path):
    runs = [fake_run("r1", ["a/x", "b/y"]), fake_run("r2", ["a/x", "b/y"], tolerance=1)]
    out = leaderboard(runs, Judge(), "a/judge", tmp_path / "c.jsonl")
    assert any("2 of 2 groups have a single run" in w for w in out["warnings"])
    assert any("a/x" in w and "family" in w for w in out["warnings"])


def test_forfeits_never_call_the_judge(tmp_path):
    runs = [fake_run("ok", ["a/x", "b/y"]),
            fake_run("bad", ["b/y", "a/x"], failed="api down"),
            fake_run("bad2", ["a/x", "c/z"], failed="api down")]
    judge = Judge()
    cache = tmp_path / "c.jsonl"
    out = leaderboard(runs, judge, "j/judge", cache, bootstrap=0)
    assert judge.calls == 0 and out["forfeits"] == 3 and out["pairs"] == 3
    assert out["scheduled_pairs"] == 3 and out["skipped_pairs"] == 0
    assert out["by_judge"]["j/judge"]["scheduled"] == 0
    assert {r["judge"] for r in out["records"]} == {"forfeit"}
    assert cache.read_text() == ""
    scores = {frozenset((r["a"], r["b"])): r["score_a"] if r["a"] < r["b"] else 1 - r["score_a"]
              for r in out["records"]}
    assert scores[frozenset({"bad", "bad2"})] == 0.5
    wins = {r["a"] if r["score_a"] == 1 else r["b"] for r in out["records"] if r["score_a"] != 0.5}
    assert wins == {"ok"}
    assert out["flip_rate"] is None
    assert max(r["games"] for r in out["table"]) >= 2


def test_judgments_are_cached_and_ignored_across_judge_versions(tmp_path):
    runs = [fake_run("r1", ["a/x", "b/y"]), fake_run("r2", ["b/y", "a/x"])]
    cache = tmp_path / "c.jsonl"
    judge = Judge()
    out = leaderboard(runs, judge, "j/judge", cache, bootstrap=0)
    assert judge.calls == 2 and out["flip_rate"] == 1.0
    leaderboard(runs, judge, "j/judge", cache, bootstrap=0)
    assert judge.calls == 2  # cached
    assert json.loads(cache.read_text().splitlines()[0])["judge_version"] == JUDGE_VERSION
    stale = [dict(json.loads(line), judge_version=JUDGE_VERSION + 1) for line in cache.read_text().splitlines()]
    cache.write_text("\n".join(json.dumps(x) for x in stale) + "\n")
    leaderboard(runs, judge, "j/judge", cache, bootstrap=0)
    assert judge.calls == 4
    assert len(cache.read_text().splitlines()) == 2 * len(stale)  # old lines are kept


def test_unresolved_judgments_are_saved_excluded_and_retried(tmp_path):
    runs = [fake_run("r1", ["a/x", "a/x"]), fake_run("r2", ["b/y", "b/y"])]
    cache = tmp_path / "c.jsonl"
    client = ScriptedClient(['{}', '{"winner": 2}'])
    out = leaderboard(runs, client, "j/judge", cache, bootstrap=0)
    assert out["scheduled_pairs"] == 1 and out["pairs"] == 0 and out["skipped_pairs"] == 1
    assert out["unresolved_judgments"] == 1 and out["table"] == []
    assert out["flip_rate"] is None
    assert out["by_judge"]["j/judge"]["unresolved"] == 1
    assert out["by_judge"]["j/judge"]["ties"] == 0
    original = cache.read_text()
    assert json.loads(original)["responses"][0]["raw_text"] == '{}'
    cached = leaderboard(runs, None, "j/judge", cache, bootstrap=0, cached_only=True)
    assert cached["unresolved_judgments"] == 1 and cached["pairs"] == 0
    assert cache.read_text() == original
    failed_retry = leaderboard(runs, ScriptedClient(['{}', '{}']), "j/judge", cache, bootstrap=0)
    assert failed_retry["pairs"] == 0 and failed_retry["unresolved_judgments"] == 1
    assert len(cache.read_text().splitlines()) == 2
    client = ScriptedClient(['{"winner": 1}', '{"winner": 2}'])
    retry = leaderboard(runs, client, "j/judge", cache, bootstrap=0)
    assert len(client.calls) == 2 and retry["pairs"] == 1 and retry["unresolved_judgments"] == 0
    assert cache.read_text().startswith(original) and len(cache.read_text().splitlines()) == 3
    cached = leaderboard(runs, None, "j/judge", cache, bootstrap=0, cached_only=True)
    assert cached["pairs"] == 1 and cached["new_judging_cost"]["known_cost"] == 0


def test_panel_continues_after_api_failure_and_reports_cost(tmp_path):
    runs = [fake_run(f"r{i}", [f"m{i}/x"] * 2) for i in range(3)]

    class Client:
        def complete(self, model, messages):
            if model == "j/broken":
                raise LLMError("service unavailable")
            return Completion('{"winner": "tie", "reason": "Equally strong."}', model, cost=0.02)

    out = leaderboard(runs, Client(), ["j/broken", "k/working"], tmp_path / "c.jsonl", bootstrap=0)
    assert out["pairs"] == 3 and out["unresolved_judgments"] == 1
    assert out["flip_rate"] == 0 and out["judge_agreement"] is None
    assert out["by_judge"]["j/broken"]["resolved"] == 0
    assert out["by_judge"]["k/working"]["ties"] == 3
    assert out["by_judge"]["j/broken"]["unattempted"] == 2
    assert out["new_judging_cost"]["known_cost"] == pytest.approx(0.12)
    assert out["new_judging_cost"]["missing_cost_calls"] == 1
    assert len(out["records"]) == 4
    assert all(row["win_rate"] == 0.5 for row in out["table"])


def test_persistent_api_failure_stops_judge_and_reports_missing_cache(tmp_path):
    runs = [fake_run(f"r{i}", [f"m{i}/x"] * 2) for i in range(4)]
    cache = tmp_path / "c.jsonl"

    class Client:
        calls = 0

        def complete(self, model, messages):
            self.calls += 1
            raise LLMError("invalid credentials")

    client = Client()
    out = leaderboard(runs, client, "j/judge", cache, bootstrap=0)
    assert client.calls == 1 and out["scheduled_pairs"] == 6
    assert out["pairs"] == 0 and out["skipped_pairs"] == 6
    assert out["by_judge"]["j/judge"]["unattempted"] == 5
    assert out["by_judge"]["j/judge"]["unresolved"] == 1
    assert len(cache.read_text().splitlines()) == 1
    out = leaderboard(runs, None, "j/judge", cache, bootstrap=0, cached_only=True)
    assert out["by_judge"]["j/judge"]["missing_cached"] == 5
    assert out["by_judge"]["j/judge"]["scheduled"] == 6
    assert out["by_judge"]["j/judge"]["unresolved"] == 1


def test_per_judge_explicit_ties_do_not_include_order_flips(tmp_path):
    runs = [fake_run("r1", ["a/x"] * 2), fake_run("r2", ["b/y"] * 2)]
    out = leaderboard(runs, Judge(), "j/judge", tmp_path / "c.jsonl", bootstrap=0)
    assert out["by_judge"]["j/judge"]["ties"] == 0
    assert out["by_judge"]["j/judge"]["order_flips"] == 1
    assert out["records"][0]["winner"] == "tie"


def test_cached_judgments_follow_inputs_when_pair_order_is_reversed(tmp_path):
    runs = [fake_run("r1", ["a/x", "b/y"]), fake_run("r2", ["b/y", "a/x"])]
    cache = tmp_path / "c.jsonl"
    judge = Judge()
    first = leaderboard(runs, judge, "j/judge", cache, bootstrap=0, pairs=[("r1", "r2")])
    saved = cache.read_bytes()
    second = leaderboard(runs, judge, "j/judge", cache, bootstrap=0, pairs=[("r2", "r1")])
    assert judge.calls == 2
    assert first["records"] == second["records"]
    assert cache.read_bytes() == saved


@pytest.mark.parametrize("change", ["lyrics", "checks", "scenario", "template", "reference"])
def test_judgments_are_invalidated_when_blind_inputs_change(tmp_path, change):
    runs = copy.deepcopy([fake_run("r1", ["a/x", "b/y"]), fake_run("r2", ["b/y", "a/x"])])
    runs[0]["verification"] = {"opening": {"lines": [
        {"index": 1, "target": 4, "count": 4, "syllables_ok": True}]}}
    original = copy.deepcopy(runs)
    cache = tmp_path / "c.jsonl"
    judge = Judge()
    leaderboard(runs, judge, "j/judge", cache, bootstrap=0, mix=True)
    saved = cache.read_bytes()
    if change == "lyrics":
        runs[0]["parts"]["opening"]["lines"] = ["We see the stars"]
    elif change == "checks":
        runs[0]["verification"]["opening"]["lines"][0].update(count=5, syllables_ok=False)
    elif change == "scenario":
        runs[0]["scenario_snapshot"]["text"] = "another synthetic setup"
    elif change == "template":
        runs[0]["spec_snapshot"]["sections"]["opening"]["lines"][0]["syllables"] = 5
    else:
        runs[0]["spec_snapshot"]["sections"]["opening"]["lines"][0]["reference"] = "We see the stars"
    leaderboard(runs, judge, "j/judge", cache, bootstrap=0, mix=True)
    assert judge.calls == 4
    assert cache.read_bytes().startswith(saved)
    assert len(cache.read_text().splitlines()) == 2
    # Both versions remain usable when the same blind inputs are seen again.
    leaderboard(original, judge, "j/judge", cache, bootstrap=0, mix=True)
    leaderboard(runs, judge, "j/judge", cache, bootstrap=0, mix=True)
    assert judge.calls == 4


def test_same_version_rescore_invalidates_judgment_cache(tmp_path):
    lyrics = ["We watch the light\nWe walk back home", "The sky is bright",
              "You take the road", "I take the train", "Now we walk back home"]
    runs = [Song(RunConfig(models, track="freeform"),
                 ScriptedClient([f"<lyrics>{text}</lyrics>" for text in lyrics])).run()
            for models in (["a/x", "b/y"], ["b/y", "a/x"])]
    cache = tmp_path / "c.jsonl"
    judge = Judge()
    leaderboard(runs, judge, "j/judge", cache, bootstrap=0)
    revised = load_spec("two_voices")
    revised.syllable_overrides["bright"] = 2
    rescored = [rescore(r, revised) for r in runs]
    assert [r["scoring_version"] for r in rescored] == [r["scoring_version"] for r in runs]
    assert rescored[0]["verification"] != runs[0]["verification"]
    leaderboard(rescored, judge, "j/judge", cache, bootstrap=0)
    assert judge.calls == 4


def test_cache_ignores_changes_outside_blind_inputs(tmp_path):
    runs = [fake_run("r1", ["a/x", "b/y"]), fake_run("r2", ["b/y", "a/x"])]
    cache = tmp_path / "c.jsonl"
    judge = Judge()
    leaderboard(runs, judge, "j/judge", cache, bootstrap=0)
    runs[0]["usage"] = {"cost": 12.0}
    runs[0]["created"] = "a different creation timestamp"
    runs[0]["scores"]["by_singer"]["1"]["adherence"] = 0.5
    leaderboard(runs, judge, "j/judge", cache, bootstrap=0)
    assert judge.calls == 2


@pytest.mark.parametrize("hashes", [{}, {"a_input_sha256": "a" * 64},
                                   {"a_input_sha256": None, "b_input_sha256": "b" * 64},
                                   {"a_input_sha256": "x" * 64, "b_input_sha256": "b" * 64}])
def test_unverifiable_cache_rows_are_ignored_and_never_rewritten(tmp_path, hashes):
    runs = [fake_run("r1", ["a/x", "b/y"]), fake_run("r2", ["b/y", "a/x"])]
    cache = tmp_path / "c.jsonl"
    old = {"a": "r1", "b": "r2", "winner": "a", "score_a": 1.0, "votes": ["a", "a"],
           "judge": "j/judge", "judge_version": JUDGE_VERSION, **hashes}
    saved = json.dumps(old) + "\n"
    cache.write_text(saved)
    judge = Judge()
    cached = leaderboard(runs, judge, "j/judge", cache, bootstrap=0, cached_only=True)
    assert cached["pairs"] == 0 and judge.calls == 0
    assert cache.read_text() == saved
    fresh = leaderboard(runs, judge, "j/judge", cache, bootstrap=0)
    assert fresh["pairs"] == 1 and judge.calls == 2
    assert cache.read_text().startswith(saved)
    assert len(cache.read_text().splitlines()) == 2


def test_flip_rate_counts_disagreeing_votes(tmp_path, monkeypatch):
    votes = iter([["a", "a"], ["a", "b"]])

    def fake(a, b, client, judge):
        v = next(votes)
        return {"a": a["id"], "b": b["id"], "winner": "tie", "score_a": sum(x == "a" for x in v) / 2,
                "votes": v, "judge": judge, "judge_version": JUDGE_VERSION}

    monkeypatch.setattr(lb, "pairwise", fake)
    runs = [fake_run("r0", ["a/x", "b/y"]), fake_run("r1", ["b/y", "a/x"]), fake_run("r2", ["b/y", "a/x"])]
    out = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", max_pairs=2, bootstrap=0)
    assert out["flip_rate"] == 0.5


def test_pair_selection_is_balanced_and_reuses_cached(tmp_path, monkeypatch):
    seen = []

    def fake(a, b, client, judge):
        seen.append((a["id"], b["id"]))
        return {"a": a["id"], "b": b["id"], "winner": "a", "score_a": 1.0, "votes": ["a", "a"],
                "judge": judge, "judge_version": JUDGE_VERSION}

    monkeypatch.setattr(lb, "pairwise", fake)
    runs = [fake_run(f"r{i}", ["a/x", "b/y"], chorus=1) for i in range(6)]
    runs += [fake_run(f"s{i}", ["b/y", "a/x"], chorus=1) for i in range(6)]
    cache = tmp_path / "c.jsonl"
    out = leaderboard(runs, None, "j/judge", cache, max_pairs=12, seed=3, bootstrap=0)
    assert out["pairs"] == 12
    per_run = {}
    for a, b in seen:
        for r in (a, b):
            per_run[r] = per_run.get(r, 0) + 1
    assert set(per_run) == {r["id"] for r in runs}
    assert set(per_run.values()) == {2}
    # A rerun with a bigger budget reuses all cached pairs and pays only for the new ones.
    before = len(seen)
    out = leaderboard(runs, None, "j/judge", cache, max_pairs=18, seed=3, bootstrap=0)
    assert out["pairs"] == 18 and len(seen) - before == 6


def test_failed_runs_do_not_dominate_comparison_schedule(tmp_path, monkeypatch):
    a_wins(monkeypatch)
    runs = [fake_run(f"r{i}", [f"vendor/m{i}"] * 2) for i in range(12)]
    cache = tmp_path / "c.jsonl"
    before = leaderboard(runs, None, "j/judge", cache, max_pairs=24, seed=7, bootstrap=0)
    runs[0]["failed"] = {"error": "API failure"}
    after = leaderboard(runs, None, "j/judge", cache, max_pairs=24, seed=7, bootstrap=0)
    pairs = lambda board: {frozenset((r["a"], r["b"])) for r in board["records"]}
    assert pairs(before) == pairs(after)
    assert after["forfeits"] <= 5


def test_bootstrap_brackets_the_estimate_and_can_be_disabled(tmp_path, monkeypatch):
    rng = random.Random(7)

    def fake(a, b, client, judge):
        s = 1.0 if rng.random() < 0.7 else 0.0
        return {"a": a["id"], "b": b["id"], "winner": "a", "score_a": s, "votes": ["a", "a"],
                "judge": judge, "judge_version": JUDGE_VERSION}

    monkeypatch.setattr(lb, "pairwise", fake)
    runs = [fake_run(f"r{i}", ["a/x", "a/x"]) for i in range(4)]
    runs += [fake_run(f"s{i}", ["b/y", "b/y"]) for i in range(4)]
    runs += [fake_run(f"t{i}", ["c/z", "c/z"]) for i in range(4)]
    out = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", max_pairs=None, bootstrap=50)
    assert out["table"]
    for row in out["table"]:
        assert row["elo_lo"] <= row["elo"] <= row["elo_hi"]
    again = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", max_pairs=None, bootstrap=50)
    assert again["table"] == out["table"]
    off = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", max_pairs=None, bootstrap=0)
    assert all(r["elo_lo"] is None and r["elo_hi"] is None for r in off["table"])


def test_gate_stats_counts_a_self_duet_once_and_keys_by_spec():
    solo = fake_run("r1", ["a/x", "a/x"])
    solo["turns"][0]["retries"] = 2
    mixed = fake_run("r2", ["a/x", "b/y"], failed="boom")
    rows = gate_stats([solo, mixed])
    assert list(rows[0])[0] == "spec"
    by = {r["model"]: r for r in rows}
    assert by["a/x"]["spec"] == "two_voices"
    assert by["a/x"]["songs"] == 2 and by["a/x"]["failed"] == 1
    assert by["b/y"]["songs"] == 1 and by["b/y"]["failed"] == 1
    assert by["a/x"]["retries_per_song"] == 1.0
    # The failed song's 3 singer-1 turns (chorus, opening, a trade line) count; only 1 was written.
    assert by["a/x"]["first_try_pass"] == 3 / 5
    lone = gate_stats([solo])
    assert lone[0]["songs"] == 1 and lone[0]["failed"] == 0


def test_panel_skips_judges_from_the_singers_families(tmp_path, monkeypatch):
    seen = []

    def fake(a, b, client, judge):
        seen.append((judge, frozenset((a["id"], b["id"]))))
        win = "a" if judge == "c/judge" else "b"
        return {"a": a["id"], "b": b["id"], "winner": win, "score_a": float(win == "a"),
                "votes": [win, win], "judge": judge, "judge_version": JUDGE_VERSION}

    monkeypatch.setattr(lb, "pairwise", fake)
    runs = [fake_run("r0", ["a/x", "a/x"]), fake_run("r1", ["b/y", "b/y"])]
    out = leaderboard(runs, None, ["a/judge", "c/judge", "d/judge"], tmp_path / "c.jsonl",
                      bootstrap=0)
    assert sorted(j for j, _ in seen) == ["c/judge", "d/judge"]
    assert out["judges"] == ["a/judge", "c/judge", "d/judge"] and out["judge"].startswith("panel:")
    assert out["judge_agreement"] == 0.0  # c and d split, so the pair counts as even
    assert {r["model"]: r["win_rate"] for r in out["table"]} == {"a/x": 0.5, "b/y": 0.5}


def test_panel_falls_back_to_everyone_when_all_conflict(tmp_path, monkeypatch):
    a_wins(monkeypatch)
    runs = [fake_run("r0", ["a/x", "a/x"]), fake_run("r1", ["b/y", "b/y"])]
    out = leaderboard(runs, None, ["a/judge", "b/judge"], tmp_path / "c.jsonl", bootstrap=0)
    assert {r["judge"] for r in out["records"]} == {"a/judge", "b/judge"}
    assert any("whole panel" in w for w in out["warnings"])


def test_judge_cap_picks_eligible_judges_stably_and_evenly(tmp_path, monkeypatch):
    seen = []

    def fake(a, b, client, judge):
        seen.append((judge, frozenset((a["id"], b["id"]))))
        return {"a": a["id"], "b": b["id"], "winner": "a", "score_a": 1.0, "votes": ["a", "a"],
                "judge": judge, "judge_version": JUDGE_VERSION}

    monkeypatch.setattr(lb, "pairwise", fake)
    panel = ["a/judge", "c/judge", "d/judge"]
    runs = [fake_run(f"r{i}", [f"m{i}/x"] * 2) for i in range(12)]
    runs.append(fake_run("ra", ["a/x", "a/x"]))
    out = leaderboard(runs, None, panel, tmp_path / "c.jsonl", max_pairs=None, bootstrap=0,
                      max_judges=1)
    per_pair = defaultdict(list)
    for judge, pair in seen:
        per_pair[pair].append(judge)
    assert len(per_pair) == out["pairs"] == 78 and all(len(js) == 1 for js in per_pair.values())
    assert all(js != ["a/judge"] for pair, js in per_pair.items() if "ra" in pair)
    load = {j: sum(js == [j] for js in per_pair.values()) for j in panel}
    assert min(load.values()) >= 15, load  # 78 pairs over three judges: about 26 each
    assert out["judge_agreement"] is None

    # A reversed schedule, or a different panel order, picks the same judge for every pair.
    by_id = {r["id"]: r for r in runs}
    for pair, js in per_pair.items():
        a_id, b_id = sorted(pair)
        eligible, _ = lb.panel_for(panel, by_id[a_id], by_id[b_id])
        assert lb.capped(eligible, 1, b_id, a_id) == js
        assert lb.capped(list(reversed(eligible)), 1, a_id, b_id) == js
    assert lb.capped(panel, 2, "x", "y") == [j for j in panel if j in lb.capped(panel, 2, "y", "x")]
    assert lb.capped(panel, None, "x", "y") == panel == lb.capped(panel, 3, "x", "y")
    with pytest.raises(ValueError):
        leaderboard(runs, None, panel, tmp_path / "c.jsonl", max_judges=0)


def test_kept_schedule_survives_a_bigger_stage(tmp_path, monkeypatch):
    a_wins(monkeypatch)
    first = [fake_run(f"r{i}", [f"m{i}/x"] * 2) for i in range(6)]
    stage1 = leaderboard(first, None, "j/judge", tmp_path / "c.jsonl", max_pairs=5, bootstrap=0)
    assert len(stage1["schedule"]) == 5

    more = first + [fake_run(f"n{i}", [f"k{i}/x"] * 2) for i in range(6)]
    stage2 = leaderboard(more, None, "j/judge", tmp_path / "c.jsonl", max_pairs=20, bootstrap=0,
                         keep_pairs=[tuple(p) for p in stage1["schedule"]])
    assert stage2["schedule"][:5] == stage1["schedule"] and len(stage2["schedule"]) == 20
    assert len({frozenset(p) for p in stage2["schedule"]}) == 20
    seen = defaultdict(int)
    for a_id, b_id in stage2["schedule"]:
        seen[a_id] += 1
        seen[b_id] += 1
    assert all(seen[f"n{i}"] >= 2 for i in range(6))  # the new songs get opponents too

    stage3 = leaderboard(more[1:], None, "j/judge", tmp_path / "c.jsonl", max_pairs=3, bootstrap=0,
                         keep_pairs=[tuple(p) for p in stage2["schedule"]])
    assert any("aren't loaded" in w for w in stage3["warnings"])
    assert any("more than --max-pairs" in w for w in stage3["warnings"])
    assert all("r0" not in p for p in stage3["schedule"])


def test_cli_schedule_file_is_kept_and_grown(tmp_path, monkeypatch, capsys):
    from weird_ai_bench.cli import main
    a_wins(monkeypatch)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    pool = tmp_path / "pool"
    pool.mkdir()
    for i in range(5):
        (pool / f"r{i}.json").write_text(json.dumps(fake_run(f"r{i}", [f"m{i}/x"] * 2)))
    schedule = tmp_path / "schedule.json"
    args = ["leaderboard", str(pool), "--judge", "j/judge", "--bootstrap", "0",
            "--schedule", str(schedule)]
    assert main(args + ["--max-pairs", "3"]) == 0
    first = json.loads(schedule.read_text())["pairs"]
    for i in range(5, 8):
        (pool / f"r{i}.json").write_text(json.dumps(fake_run(f"r{i}", [f"m{i}/x"] * 2)))
    assert main(args + ["--max-pairs", "9"]) == 0
    second = json.loads(schedule.read_text())["pairs"]
    assert second[:3] == first and len(second) == 9
    judges = json.loads(schedule.read_text())["judges"]
    assert len(judges) == 9 and all(js == ["j/judge"] for js in judges.values())
    capsys.readouterr()


def test_judges_stay_with_their_pairs_when_the_panel_grows(tmp_path, monkeypatch):
    a_wins(monkeypatch)
    runs = [fake_run(f"r{i}", [f"m{i}/x"] * 2) for i in range(8)]
    small = ["a/judge", "c/judge"]
    first = leaderboard(runs, None, small, tmp_path / "c.jsonl", max_pairs=None, bootstrap=0,
                        max_judges=1)
    assert len(first["assignments"]) == 28
    bigger = leaderboard(runs, None, small + ["d/judge", "e/judge"], tmp_path / "c.jsonl",
                         max_pairs=None, bootstrap=0, max_judges=1,
                         keep_judges=first["assignments"])
    assert bigger["assignments"] == first["assignments"]
    fresh = leaderboard(runs, None, small + ["d/judge", "e/judge"], tmp_path / "c.jsonl",
                        max_pairs=None, bootstrap=0, max_judges=1)
    assert fresh["assignments"] != first["assignments"]  # what keeping them prevents


def test_second_judges_cover_every_family_pairing(tmp_path, monkeypatch):
    a_wins(monkeypatch)
    fams = ["f1", "f2", "f3", "f4", "f5"]
    runs = [fake_run(f"r{f}{k}", [f"{f}/m{k}"] * 2) for f in fams for k in range(3)]
    panel = ["j1/judge", "j2/judge", "j3/judge", "j4/judge"]
    out = leaderboard(runs, None, panel, tmp_path / "c.jsonl", max_pairs=None, bootstrap=0,
                      max_judges=1, second_judge_share=0.25)
    sizes = [len(js) for js in out["assignments"].values()]
    assert set(sizes) == {1, 2}
    doubled = {k for k, js in out["assignments"].items() if len(js) == 2}
    assert abs(len(doubled) - round(0.25 * len(sizes))) <= 1
    fam = lambda rid: rid[1:3]
    pairings = {frozenset((fam(a), fam(b))) for a, b in (k.split("|") for k in out["assignments"])}
    assert pairings == {frozenset((fam(a), fam(b))) for a, b in (k.split("|") for k in doubled)}
    assert out["judge_pairs"] and sum(jp["pairs"] for jp in out["judge_pairs"]) == len(doubled)
    assert all(jp["agree"] == 1.0 for jp in out["judge_pairs"])  # every judge picks song a here
    with pytest.raises(ValueError):
        leaderboard(runs, None, panel, tmp_path / "c.jsonl", second_judge_share=1.5)


def test_sensitivity_and_adjacent_comparisons(tmp_path, monkeypatch):
    def ladder(a, b, client, judge):  # lower index wins, except judge j2 sees it the other way
        win = "a" if (a["id"] < b["id"]) != (judge == "j2/judge") else "b"
        return {"a": a["id"], "b": b["id"], "winner": win, "score_a": float(win == "a"),
                "votes": [win, win], "judge": judge, "judge_version": JUDGE_VERSION}

    monkeypatch.setattr(lb, "pairwise", ladder)
    runs = [fake_run(f"r{i}", [f"m{i}/x"] * 2) for i in range(4)]
    out = leaderboard(runs, None, ["j1/judge", "j2/judge"], tmp_path / "c.jsonl", max_pairs=None,
                      bootstrap=50, sensitivity=True)
    names = [v["name"] for v in out["sensitivity"]["variants"]]
    assert names[0] == "as published" and "prior sd 0.5" in names and "prior sd 2" in names
    assert "without judge j1/judge" in names and "without judge j2/judge" in names
    alone = {v["name"]: v for v in out["sensitivity"]["variants"]}
    assert alone["without judge j2/judge"]["rank"]["m0/x"] == 1
    assert alone["without judge j1/judge"]["rank"]["m0/x"] == 4
    assert out["sensitivity"]["rank_range"]["m0/x"] == [1, 4]
    assert len(out["adjacent"]) == 3
    assert all(0 <= a["ahead_share"] <= 1 and a["elo_diff_lo"] <= a["elo_diff_hi"] for a in out["adjacent"])
    assert out["analysis"]["judges"] == ["j1/judge", "j2/judge"]


def test_intervals_ignore_draws_that_left_a_model_out(tmp_path, monkeypatch):
    def star_wins(a, b, client, judge):
        win = "a" if a["id"] == "r0" else "b" if b["id"] == "r0" else "tie"
        return {"a": a["id"], "b": b["id"], "winner": win, "score_a": {"a": 1.0, "b": 0.0}.get(win, 0.5),
                "votes": [win, win], "judge": judge, "judge_version": JUDGE_VERSION}

    monkeypatch.setattr(lb, "pairwise", star_wins)
    # One song per model: a resample of the group leaves r0 out about a third of the time.
    runs = [fake_run(f"r{i}", [f"m{i}/x"] * 2) for i in range(10)]
    out = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", max_pairs=None, bootstrap=200)
    star = next(r for r in out["table"] if r["model"] == "m0/x")
    assert star["elo_lo"] > 1000  # not pinned to the prior's mean by draws without it


def test_provider_failures_are_left_out_not_forfeited(tmp_path, monkeypatch):
    a_wins(monkeypatch)
    runs = [fake_run(f"r{i}", [f"m{i}/x"] * 2) for i in range(3)]
    runs.append(fake_run("busy", ["m9/x"] * 2, failed="m9/x: HTTP 503: overloaded"))
    runs[-1]["failed"]["kind"] = "provider"
    runs.append(fake_run("legacy", ["m8/x"] * 2,
                         failed="m8/x: {'message': 'high demand', 'code': 502}"))  # no kind saved
    runs.append(fake_run("refused", ["m7/x"] * 2, failed="m7/x: empty response (finish_reason=content_filter)"))
    out = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", max_pairs=None, bootstrap=0)
    assert out["provider_failures"] == ["busy", "legacy"]
    assert any("provider failed" in w for w in out["warnings"])
    models = {r["model"] for r in out["table"]}
    assert "m9/x" not in models and "m8/x" not in models
    assert "m7/x" in models and out["forfeits"] == 3  # a model failure still loses its pairs
    assert [lb.failure_kind(r) for r in runs] == [None, None, None, "provider", "provider", "model"]


def test_a_saved_song_with_an_empty_reply_forfeits(tmp_path, monkeypatch):
    """Songs saved before empty replies stopped a run still count as the model's failure."""
    a_wins(monkeypatch)
    runs = [fake_run(f"r{i}", [f"m{i}/x"] * 2) for i in range(3)]
    runs[2]["turns"] = [{"singer": 1, "attempts": [{"lines": ["ok"]}]},
                        {"singer": 2, "attempts": [{"lines": []}]}]
    assert [lb.failure_kind(r) for r in runs] == [None, None, "model"]
    out = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", max_pairs=None, bootstrap=0)
    assert out["forfeits"] == 2
    assert any("no lyrics" in w and "r2" in w for w in out["warnings"])
    assert out["provider_failures"] == []


def test_cached_win_plus_tie_is_rescored_without_judging_again(tmp_path, monkeypatch):
    calls = []

    def old_rule(a, b, client, judge):  # how version-8 records were saved before the 0.75 rule
        calls.append(1)
        return {"a": a["id"], "b": b["id"], "winner": "tie", "score_a": 0.5, "votes": ["a", "tie"],
                "judge": judge, "judge_version": JUDGE_VERSION, "consistent": False}

    monkeypatch.setattr(lb, "pairwise", old_rule)
    runs = [fake_run("r0", ["a/x", "a/x"]), fake_run("r1", ["b/y", "b/y"])]
    first = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", bootstrap=0)
    again = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", bootstrap=0)
    assert len(calls) == 1  # the second fit reads the cache
    for out in (first, again):
        assert {r["model"]: r["win_rate"] for r in out["table"]} == {"a/x": 0.75, "b/y": 0.25}


def test_table_reports_meter_beside_elo(tmp_path, monkeypatch):
    a_wins(monkeypatch)
    runs = [fake_run("r0", ["a/x", "a/x"]), fake_run("r1", ["b/y", "b/y"])]
    runs[1]["scores"]["by_singer"]["1"]["adherence"] = 0.5
    out = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", bootstrap=0)
    assert {r["model"]: r["meter"] for r in out["table"]} == {"a/x": 1.0, "b/y": 0.75}


def test_fixed_schedule_is_used_as_given(tmp_path, monkeypatch):
    a_wins(monkeypatch)
    runs = [fake_run(f"r{i}", [f"vendor/m{i}"] * 2) for i in range(4)]
    out = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", bootstrap=0,
                      pairs=[("r0", "r1"), ("r2", "r3"), ("r0", "r1")])
    assert [(r["a"], r["b"]) for r in out["records"]] == [("r0", "r1"), ("r2", "r3"), ("r0", "r1")]
    other = fake_run("x", ["vendor/m9"] * 2, track="freeform")
    with pytest.raises(ValueError, match="crosses groups"):
        leaderboard(runs + [other], None, "j/judge", tmp_path / "c.jsonl", bootstrap=0,
                    pairs=[("r0", "x")])


def test_cached_only_skips_missing_judgments(tmp_path, monkeypatch):
    a_wins(monkeypatch)
    runs = [fake_run(f"r{i}", [f"vendor/m{i}"] * 2) for i in range(3)]
    cache = tmp_path / "c.jsonl"
    leaderboard(runs, None, "j/judge", cache, bootstrap=0, pairs=[("r0", "r1")])
    monkeypatch.setattr(lb, "pairwise", lambda *a: pytest.fail("judged a pair"))
    out = leaderboard(runs, None, "j/judge", cache, bootstrap=0, cached_only=True,
                      pairs=[("r0", "r1"), ("r1", "r2")])
    assert out["pairs"] == 1 and any("left out" in w for w in out["warnings"])


def test_history_form_separates_groups():
    from weird_ai_bench.leaderboard import group_key
    from weird_ai_bench.llm import ScriptedClient
    from weird_ai_bench.orchestrate import RunConfig, Song
    replies = ["<lyrics>We watch the light\nWe walk back home</lyrics>", "<lyrics>The sky is bright</lyrics>",
               "<lyrics>You take the road</lyrics>", "<lyrics>I take the train</lyrics>",
               "<lyrics>Now we walk back home</lyrics>"]
    new = Song(RunConfig(["a/one", "b/two"], track="freeform"), ScriptedClient(list(replies))).run()
    old = {**new, "history": None}
    del old["history"]  # saved before the field existed: whole replies were replayed
    assert group_key(new) != group_key(old)


def test_unrepeated_songs_are_resampled_among_their_lineups_other_songs(tmp_path, monkeypatch):
    a_wins(monkeypatch)
    other = {"temperature": 0.5}  # a second group of settings
    runs = [fake_run("a1", ["a/x"] * 2), fake_run("a2", ["a/x"] * 2), fake_run("a3", ["a/x"] * 2, **other),
            fake_run("b1", ["b/y"] * 2), fake_run("b2", ["b/y"] * 2, **other),
            fake_run("c1", ["c/z"] * 2)]
    groups = defaultdict(list)
    for i, r in enumerate(runs):
        groups[group_key(r)].append(i)
    units, kinds = lb.resample_units(runs, groups, [singer_weights(r) for r in runs])
    # a's two repeats stand in for each other; b's one song per group pools across the groups;
    # a's lone song in the second group and c's only song have nothing to be swapped with.
    assert sorted(map(sorted, units)) == [[0, 1], [2], [3, 4], [5]]
    assert kinds == {"within_cell": 2, "across_groups": 2, "fixed": 2}

    out = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", max_pairs=None, bootstrap=20)
    assert out["analysis"]["resampled_songs"] == kinds
    assert any("only one their lineup wrote" in w for w in out["warnings"])
    off = leaderboard(runs, None, "j/judge", tmp_path / "c.jsonl", max_pairs=None, bootstrap=0)
    assert not any("only one their lineup wrote" in w for w in off["warnings"])


def test_one_song_per_configuration_still_moves_between_draws(monkeypatch):
    # With one song per model per group, a draw must still reweight songs, or the interval
    # would treat the single song a model wrote as the only one it could have written.
    runs = [fake_run(f"{m}{g}", [f"{m}/x"] * 2, temperature=g) for m in "abc" for g in (0.1, 0.2, 0.3)]
    groups = defaultdict(list)
    for i, r in enumerate(runs):
        groups[group_key(r)].append(i)
    weights = [singer_weights(r) for r in runs]
    pair_idx = [(i, j) for g in groups.values() for i in g for j in g if i < j]
    comps = [(weights[i], weights[j], 1.0) for i, j in pair_idx]
    seen = []
    real = lb.fit_additive_bt
    monkeypatch.setattr(lb, "fit_additive_bt", lambda c, w=None, sd=1.0: seen.append(w) or real(c, w, sd))
    lb._bootstrap(runs, groups, comps, pair_idx, real(comps), 40, 0, 1.0, weights)
    song_pairs = [n for n, p in enumerate(pair_idx) if 0 in p]
    # Song 0 drops out of some draws entirely and counts double in others.
    assert any(all(w[n] == 0 for n in song_pairs) for w in seen)
    assert any(w[n] >= 2 for w in seen for n in song_pairs)


def test_family_pairing_with_one_eligible_judge_is_reported(tmp_path, monkeypatch):
    a_wins(monkeypatch)
    runs = [fake_run("r0", ["a/x"] * 2), fake_run("r1", ["b/y"] * 2), fake_run("r2", ["d/z"] * 2)]
    panel = ["a/judge", "b/judge", "c/judge"]
    out = leaderboard(runs, None, panel, tmp_path / "c.jsonl", bootstrap=0)
    # a against b leaves only c; either against d leaves two judges.
    assert out["sole_judge_pairs"] == [{"families": ["a", "b"], "judge": "c/judge", "pairs": 1}]
    assert any("one eligible judge for 1 pairs (a vs b: c/judge on 1)" in w for w in out["warnings"])
    wider = leaderboard(runs, None, [*panel, "e/judge"], tmp_path / "c2.jsonl", bootstrap=0)
    assert wider["sole_judge_pairs"] == []
    assert not any("one eligible judge" in w for w in wider["warnings"])


def test_judge_that_follows_presentation_order_is_flagged(tmp_path):
    assert lb._lopsided(8, 0) and lb._lopsided(0, 13) and lb._lopsided(14, 1)
    assert not lb._lopsided(7, 0) and not lb._lopsided(4, 2) and not lb._lopsided(0, 0)
    runs = [fake_run(f"r{i}", [f"m{i}/x"] * 2) for i in range(5)]
    first = leaderboard(runs, Judge(1), "j/judge", tmp_path / "a.jsonl", max_pairs=None, bootstrap=0)
    summary = first["by_judge"]["j/judge"]
    assert (summary["flips_to_first_shown"], summary["flips_to_second_shown"]) == (10, 0)
    assert any("picked the first-shown song both times on 10" in w for w in first["warnings"])
    second = leaderboard(runs, Judge(2), "j/judge", tmp_path / "b.jsonl", max_pairs=None, bootstrap=0)
    assert second["by_judge"]["j/judge"]["flips_to_second_shown"] == 10
    assert any("picked the second-shown song both times on 10" in w for w in second["warnings"])


def test_gate_stats_reports_tokens_and_hides_partial_reasoning():
    def attempts(*reasoning):
        return [{"lines": ["ok"], "tokens": [100, 500], "reasoning_tokens": r} for r in reasoning]

    full = fake_run("r1", ["a/x", "a/x"])
    full["turns"][0]["attempts"], full["turns"][1]["attempts"] = attempts(300, 200), attempts(100)
    partial = fake_run("r2", ["b/y", "b/y"])
    partial["turns"][0]["attempts"], partial["turns"][1]["attempts"] = attempts(300), attempts(None)
    by = {r["model"]: r for r in gate_stats([full, partial, fake_run("r3", ["c/z", "c/z"])])}
    assert by["a/x"]["output_tokens_per_song"] == 1500 and by["a/x"]["reasoning_tokens_per_song"] == 600
    assert by["b/y"]["output_tokens_per_song"] == 1000 and by["b/y"]["reasoning_tokens_per_song"] is None
    assert by["c/z"]["output_tokens_per_song"] is None  # saved without its attempts


def test_held_out_panel_preserves_lyrics_and_assigns_primary_to_every_pair(tmp_path):
    models = ["openai/gpt-5", "anthropic/claude-sonnet-5", "google/gemini", "qwen/qwen"]
    runs = [fake_run(f"r{i}", [m, m]) for i, m in enumerate(models)]
    runs[0]["parts"]["opening"]["lines"] = ["We asked OpenAI to sing"]
    judges = ["meta/muse-spark-open", "mistralai/mistral-large-4-0"]
    cache = tmp_path / "judgments.jsonl"
    client = ScriptedClient(['{"winner": 1}', '{"winner": 2}'] * 5)
    result = leaderboard(runs, client, judges, cache, max_pairs=4, bootstrap=0, held_out_panel=True)
    panels = list(result["assignments"].values())
    assert panels.count(judges[:1]) == 3 and panels.count(judges) == 1
    assert len(client.calls) == 10
    prompts = [call["messages"][0]["content"] for call in client.calls]
    assert any("We asked OpenAI to sing" in p for p in prompts)
    assert all("openai/gpt-5" not in p for p in prompts)
    assert lb._judge_input_hash(runs[0]) != lb._judge_input_hash(runs[0], verbatim=True)
    with pytest.raises(ValueError, match="outside the writer families"):
        leaderboard(runs, client, [models[0], judges[1]], cache, held_out_panel=True)


def test_bootstrap_uses_song_pigeonhole_weights_without_pair_multiplier(monkeypatch):
    runs = [fake_run(f"{m}{k}", [f"{m}/x"] * 2) for m in "abc" for k in range(4)]
    groups = defaultdict(list)
    for i, r in enumerate(runs):
        groups[group_key(r)].append(i)
    weights = [singer_weights(r) for r in runs]
    pair_idx = [(i, j) for i in range(len(runs)) for j in range(i + 1, len(runs))
                if runs[i]["config"]["models"] != runs[j]["config"]["models"]]
    comps = [(weights[i], weights[j], 1.0) for i, j in pair_idx]
    seen = []
    real = lb.fit_additive_bt
    monkeypatch.setattr(lb, "fit_additive_bt", lambda c, w=None, sd=1.0: seen.append(w) or real(c, w, sd))
    lb._bootstrap(runs, groups, comps, pair_idx, real(comps), 20, 0, 1.0, weights)
    # In a pure song-level pigeonhole bootstrap over 3 models x 4 songs, every draw has
    # sum_{i in A, j in B} counts[i] * counts[j] = 4 * 4 = 16 per model pair -> total 48.
    assert all(sum(w) == 48 for w in seen)


def test_panel_metadata_reflects_expanded_keep_judges_and_client_settings(tmp_path):
    models = ["openai/gpt-5", "anthropic/claude-sonnet-5", "google/gemini"]
    runs = [fake_run(f"r{i}", [m, m]) for i, m in enumerate(models)]
    judges = ["meta/muse-spark-open", "mistralai/mistral-large-4-0"]
    cache = tmp_path / "judgments.jsonl"

    class ConfiguredClient(ScriptedClient):
        def __init__(self, responses, temperature=None, effort=None, seed=None):
            super().__init__(responses)
            self.temperature = temperature
            self.effort = effort
            self.seed = seed

    client = ConfiguredClient(['{"winner": 1}', '{"winner": 2}'] * 6, temperature=0.0, effort="medium", seed=42)
    keep_judges = {lb.pair_key(runs[i]["id"], runs[j]["id"]): list(judges)
                   for i in range(3) for j in range(i + 1, 3)}
    out = leaderboard(runs, client, judges, cache, max_pairs=3, bootstrap=0,
                      held_out_panel=True, keep_judges=keep_judges, include_check_notes=False)
    an = out["analysis"]
    assert an["panel_source"] == "schedule"
    assert an["assigned_judges_per_pair"] == {"min": 2, "max": 2, "mean": 2.0, "counts": {"2": 3}}
    assert an["include_check_notes"] is False
    assert an["judge_temperature"] == 0.0
    assert an["judge_effort"] == "medium"
    assert an["judge_seed"] == 42
    # Changing judge sampling settings misses the cache rather than mislabeling old verdicts.
    other = ConfiguredClient(['{"winner": 1}', '{"winner": 2}'] * 6, temperature=0.7, effort="medium", seed=42)
    leaderboard(runs, other, judges, cache, max_pairs=3, bootstrap=0,
                held_out_panel=True, keep_judges=keep_judges, include_check_notes=False)
    assert len(other.calls) == 12


def test_prompt_version_separates_new_runs_from_historical_runs():
    r_new = Song(RunConfig(["a/x", "b/y"], track="freeform"),
                 ScriptedClient(["<lyrics>We chase the dawn\nWe head for town</lyrics>",
                                 "<lyrics>A moon stays high</lyrics>", "<lyrics>Take me along</lyrics>",
                                 "<lyrics>I'll meet you there</lyrics>", "<lyrics>Now we head for town</lyrics>"])).run()
    r_old = {k: v for k, v in r_new.items() if k != "prompt_version"}
    assert r_new["prompt_version"] == 2
    assert group_key(r_new) != group_key(r_old)
