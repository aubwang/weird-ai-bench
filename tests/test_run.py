"""End-to-end runs and regression checks using the synthetic template."""

import json
import math
from dataclasses import asdict

import pytest
import yaml

from weird_ai_bench.cli import main
from weird_ai_bench.judge import pairwise, rubric
from weird_ai_bench.leaderboard import fit_additive_bt, gate_stats, group_key
from weird_ai_bench.llm import LLMError, ScriptedClient
from weird_ai_bench.orchestrate import ConfigError, Song, RunConfig, render_sheet, rescore, save
from weird_ai_bench.prompts import parse_lyrics
from weird_ai_bench.spec import load_spec, result_spec


CHORUS = "<lyrics>We chase the dawn\nWe head for town</lyrics>"
OPENING = "<lyrics>A moon stays high</lyrics>"
BAD = "<lyrics>A moon stays very high</lyrics>"
TAIL = ["<lyrics>Take me along</lyrics>", "<lyrics>I'll meet you there</lyrics>",
        "<lyrics>Now we head for town</lyrics>"]


def script():
    return [CHORUS, OPENING, *TAIL]


def test_strict_retries_and_hides_failed_draft(tmp_path):
    client = ScriptedClient([CHORUS, BAD, OPENING, *TAIL])
    r = Song(RunConfig(["a/one", "b/two"]), client).run()
    turn = next(t for t in r["turns"] if t["section"] == "opening")
    assert turn["retries"] == 1 and not turn["first_try_pass"] and turn["final_pass"]
    assert "very bright" not in " ".join(m["content"] for m in r["threads"]["2"])
    assert r["scores"]["strict_pass"]
    jp, mp = save(r, tmp_path)
    assert json.loads(jp.read_text())["id"] == r["id"]
    assert "Opening" in mp.read_text()


def test_freeform_does_not_retry():
    r = Song(RunConfig(["a/one", "b/two"], track="freeform"),
             ScriptedClient([CHORUS, BAD, *TAIL])).run()
    assert not r["scores"]["strict_pass"]
    assert all(t["retries"] == 0 for t in r["turns"])
    assert r["scores"]["by_singer"]["1"]["adherence"] < 1
    assert r["scores"]["by_singer"]["2"]["adherence"] == 1


def test_strict_exhausts_retries_and_continues():
    r = Song(RunConfig(["a/one", "b/two"], max_retries=2),
             ScriptedClient([CHORUS, BAD, BAD, BAD, *TAIL])).run()
    assert r["turns"][1]["retries"] == 2
    assert not r["turns"][1]["final_pass"]
    assert r["parts"]["ending"]["lines"] == ["Now we head for town"]


def test_chorus_can_be_written_by_second_singer():
    client = ScriptedClient(script())
    r = Song(RunConfig(["a/one", "b/two"], chorus="2"), client).run()
    assert client.calls[0]["model"] == "b/two"
    assert r["parts"]["refrain"]["author"] == 2
    assert r["scores"]["strict_pass"]


def test_anonymous_and_assigned_names():
    with pytest.raises(ConfigError):
        Song(RunConfig(["a/one", "b/two"], names="anonymous"), ScriptedClient())
    with pytest.raises(ConfigError):
        Song(RunConfig(["a/one", "b/two"], names="assigned"), ScriptedClient())
    d = Song(RunConfig(["a/one", "b/two"], names="assigned", personas=["North", "South"]), ScriptedClient())
    assert "You are Singer 1, North" in d.threads[1][0]["content"]
    d = Song(RunConfig(["a/one", "b/two"], names="anonymous", scenario="none"), ScriptedClient())
    assert "a/one" not in d.threads[1][0]["content"]


def test_parse_annotations_and_keep_adlibs():
    text = "<lyrics>\n1. The sky is bright [4]\n**We head home** (3)\nWe walk home <adlib>home</adlib>\n</lyrics>"
    assert parse_lyrics(text) == ["The sky is bright", "We head home", "We walk home <adlib>home</adlib>"]


def test_parse_with_one_tag_missing():
    assert parse_lyrics("The sky is bright\nWe head home\n</lyrics>") == ["The sky is bright", "We head home"]
    assert parse_lyrics("Here you go:\n<lyrics>\nThe sky is bright") == ["The sky is bright"]


def test_blind_judging_and_stats():
    r = Song(RunConfig(["a/one", "b/two"]), ScriptedClient(script())).run()
    assert "a/one" not in render_sheet(r, blind=True)
    jc = ScriptedClient(['{"singability":8,"humor":9,"parody_craft":7,"coherence":8,"interplay":9,"notes":"ok"}'])
    j = rubric(r, jc, "a/judge")
    assert j["scores"]["humor"] == 9 and "warning" in j
    for votes, winner in [(['{"winner":1}', '{"winner":2}'], "a"),
                          (['{"winner":1}', '{"winner":1}'], "tie")]:
        assert pairwise(r, dict(r, id="other"), ScriptedClient(votes), "c/judge")["winner"] == winner
    assert all(row["first_try_pass"] == 1 for row in gate_stats([r]))


def test_judge_is_told_when_repetition_is_a_refrain():
    spec = load_spec("two_voices")
    for line in spec.sections["refrain"].lines:
        line.refrain = "A"
    result = Song(RunConfig(["a/one", "b/two"]), ScriptedClient(script()), spec=spec).run()
    judge = ScriptedClient(['{"singability":8,"humor":8,"parody_craft":8,"coherence":8,"interplay":8}'])
    rubric(result, judge, "c/judge")
    prompt = judge.calls[0]["messages"][0]["content"]
    assert "deliberate refrains" in prompt
    assert "Refrain lines 1, 2" in prompt


@pytest.mark.parametrize("n", [10, 100, 200, 1000])
def test_bt_recovers_majority_at_different_sample_sizes(n):
    a_c, b_c = {"a": 0.5, "c": 0.5}, {"b": 0.5, "c": 0.5}
    comps = [(a_c, b_c, 1.0)] * (n * 6 // 10) + [(a_c, b_c, 0.0)] * (n * 4 // 10)
    # A flat prior recovers the observed rate; the default prior shrinks small samples toward even.
    strengths = fit_additive_bt(comps, prior_sd=1e6)
    probability = 1 / (1 + math.exp(-0.5 * (strengths["a"] - strengths["b"])))
    assert probability == pytest.approx(0.6, abs=0.001)
    shrunk = fit_additive_bt(comps)
    assert 0 < shrunk["a"] - shrunk["b"] < strengths["a"] - strengths["b"]


@pytest.mark.parametrize("spec_id", ["custom_song", "two_voices"])
def test_custom_spec_survives_source_removal(tmp_path, spec_id):
    spec = load_spec()
    spec.id = spec_id
    spec.title = "Custom template"
    spec.sections["opening"].label = "Custom opening"
    path = tmp_path / "custom.yaml"
    path.write_text(yaml.safe_dump(asdict(spec)))
    r = Song(RunConfig(["a/one", "b/two"], spec=str(path)), ScriptedClient(script())).run()
    jp, mp = save(r, tmp_path / "runs")
    path.unlink()
    loaded = json.loads(jp.read_text())
    assert asdict(result_spec(loaded)) == asdict(spec)
    assert "Custom opening" in render_sheet(loaded)
    assert "Custom template" in mp.read_text()
    judge = ScriptedClient(['{"singability":8,"notes":"ok"}'])
    rubric(loaded, judge, "c/judge")
    assert "Custom template" in judge.calls[0]["messages"][0]["content"]


def test_legacy_run_and_template_grouping():
    from copy import deepcopy
    r = Song(RunConfig(["a/one", "b/two"]), ScriptedClient(script())).run()
    other = deepcopy(r)
    other["spec_snapshot"]["sections"]["opening"]["lines"][0]["syllables"] += 1
    assert group_key(r) != group_key(other)
    key = group_key(r)
    del r["spec_snapshot"]
    assert "Opening" in render_sheet(r)
    assert group_key(r) == key


@pytest.mark.parametrize("track", ["freeform", "strict"])
def test_a_reply_with_no_lyrics_fails_the_song_as_the_models(track, tmp_path):
    """Working with no lyrics (say, reasoning that ran out of tokens) is a model failure."""
    empty = "Let me count the syllables first. Line 1 has"
    song = Song(RunConfig(["a/one", "b/two"], track=track, max_retries=1),
                ScriptedClient([empty, empty]))
    with pytest.raises(LLMError) as e:
        song.run()
    assert e.value.kind == "model" and "no lyrics" in str(e.value)
    r = song.failed_result(str(e.value), e.value.kind)
    assert r["failed"]["kind"] == "model" and r["failed"]["section"] == "refrain"
    assert r["turns"][-1]["attempts"][-1]["response"] == empty  # the reply is kept
    assert len(r["turns"][-1]["attempts"]) == (2 if track == "strict" else 1)
    assert not r["scores"]["strict_pass"]
    save(r, tmp_path)


@pytest.mark.parametrize("command", ["run", "matrix"])
@pytest.mark.parametrize("failure", ["api", "json"])
def test_judge_failure_keeps_song(monkeypatch, tmp_path, command, failure):
    monkeypatch.setattr("weird_ai_bench.cli._client", lambda args: ScriptedClient(script()))
    def fail_judge(*args):
        if failure == "api":
            raise LLMError("simulated judge outage")
        raise ValueError("invalid judge JSON")
    monkeypatch.setattr("weird_ai_bench.judge.rubric", fail_judge)
    args = [command, "--judge", "c/judge", "--out", str(tmp_path)]
    args += (["--model", "a/one", "--model", "b/two"] if command == "run"
             else ["--models", "a/one", "--include-self", "--workers", "1"])
    if command == "run" and failure == "json":
        with pytest.raises(ValueError):
            main(args)
    else:
        assert main(args) == 1
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1
    r = json.loads(files[0].read_text())
    assert r["scores"]["strict_pass"] and "judge" not in r
    assert files[0].with_suffix(".md").exists()


class FailsOn(ScriptedClient):
    def __init__(self, responses, fail_on):
        super().__init__(responses)
        self.fail_on = fail_on

    def complete(self, model, messages):
        if len(self.calls) + 1 == self.fail_on:
            raise LLMError("boom")
        return super().complete(model, messages)


@pytest.mark.parametrize("fail_on, section, written, adherence", [
    (2, "opening", ["refrain"], (1 / 2, 0)),
    (3, "exchange", ["refrain", "opening"], (3 / 4, 0)),
    (5, "ending", ["refrain", "opening", "exchange"], (1, 0.5)),
])
def test_failed_run_is_kept_with_zeros_for_the_rest(fail_on, section, written, adherence, tmp_path):
    song = Song(RunConfig(["a/one", "b/two"]), FailsOn(script(), fail_on))
    with pytest.raises(LLMError):
        song.run()
    r = song.failed_result("boom")
    assert r["failed"] == {"error": "boom", "section": section, "kind": "model"}
    assert not r["scores"]["strict_pass"]
    assert [k for k, p in r["parts"].items() if p["lines"]] == written
    assert all(p["author"] for p in r["parts"].values())
    by = r["scores"]["by_singer"]
    assert (by["1"]["adherence"], by["2"]["adherence"]) == pytest.approx(adherence)
    assert r["scores"]["adherence"][section] == 0
    assert r["verification"][section]["structure_errors"]
    sheet = render_sheet(r)
    assert f"_Failed during {song.spec.sections[section].label}: boom_" in sheet
    assert "Failed" not in render_sheet(r, blind=True)
    save(r, tmp_path)
    again = rescore(json.loads(json.dumps(r)))
    assert again["failed"] == r["failed"] and not again["scores"]["strict_pass"]
    assert again["scores"] == r["scores"] and again["parts"] == r["parts"]


def test_failed_trade_keeps_lines_written_so_far():
    song = Song(RunConfig(["a/one", "b/two"]), FailsOn(script(), 4))
    with pytest.raises(LLMError):
        song.run()
    r = song.failed_result("boom")
    assert r["failed"]["section"] == "exchange"
    assert r["parts"]["exchange"] == {"lines": ["Take me along"], "author": [1, 2]}
    assert r["scores"]["by_singer"]["2"]["adherence"] == 0


def test_reply_without_tags_is_not_lyrics():
    # A cut-off reply that never reached its tags is working, not a sung line.
    assert parse_lyrics("Line 3 must rhyme with late. Count: we(1) can(2) co(3)-op(4)") == []


def test_thread_keeps_only_the_lyrics_of_each_reply():
    working = "Count: The(1) sky(2) is(3) bright(4). Good.\n<lyrics>\nThe sky is bright\n</lyrics>\nDone."
    replies = [CHORUS_REPLY_WITH_WORK, working, *TAIL_REPLIES]
    song = Song(RunConfig(["a/one", "b/two"], track="freeform"), ScriptedClient(replies))
    r = song.run()
    sent = [m["content"] for t in song.threads.values() for m in t if m["role"] == "assistant"]
    assert sent and all(m.startswith("<lyrics>") and m.endswith("</lyrics>") for m in sent)
    assert not any("Count:" in m for m in sent)
    # The saved attempt still has the whole reply, and the run records the history form.
    assert any("Count:" in a["response"] for t in r["turns"] for a in t["attempts"])
    assert r["history"] == "lyrics"


CHORUS_REPLY_WITH_WORK = "I'll keep it short.\n<lyrics>\nWe watch the light\nWe walk back home\n</lyrics>"
TAIL_REPLIES = ["<lyrics>You take the road</lyrics>", "<lyrics>I take the train</lyrics>",
                "<lyrics>Now we walk back home</lyrics>"]


def test_run_saves_reasoning_tokens_per_attempt_and_in_usage():
    class Reasoner(ScriptedClient):
        def complete(self, model, messages):
            comp = super().complete(model, messages)
            comp.reasoning_tokens = 40 if model == "a/one" else None  # b's provider doesn't say
            comp.cached_tokens = 7
            return comp

    r = Song(RunConfig(["a/one", "b/two"], track="freeform"), Reasoner(script())).run()
    by_model = {t["model"]: t["attempts"][0] for t in r["turns"]}
    assert by_model["a/one"]["reasoning_tokens"] == 40 and by_model["a/one"]["cached_tokens"] == 7
    assert by_model["b/two"]["reasoning_tokens"] is None
    mine = sum(t["model"] == "a/one" for t in r["turns"])
    assert r["usage"]["reasoning_tokens"] == 40 * mine
    assert r["usage"]["reasoning_unreported_calls"] == len(r["turns"]) - mine
