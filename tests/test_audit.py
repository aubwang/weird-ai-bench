"""Tests for study_report fixes, prompt copy disclosure, and blind_audit tooling."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import blind_audit  # noqa: E402
import study_report  # noqa: E402
from weird_ai_bench.judge import JUDGE_VERSION, pair_models  # noqa: E402
from weird_ai_bench.leaderboard import _judge_input_hash  # noqa: E402
from weird_ai_bench.llm import ScriptedClient  # noqa: E402
from weird_ai_bench.orchestrate import RunConfig, Song  # noqa: E402
from weird_ai_bench.prompts import system_prompt  # noqa: E402
from weird_ai_bench.scenario import load_scenario  # noqa: E402
from weird_ai_bench.spec import load_spec  # noqa: E402
from weird_ai_bench.verify import COPY_GRAM, COPY_SHARE  # noqa: E402


def _make_run(model: str, lines_opening: str, lines_chorus: str = "We chase the dawn\nWe head for town") -> dict:
    replies = [
        f"<lyrics>{lines_chorus}</lyrics>",
        f"<lyrics>{lines_opening}</lyrics>",
        "<lyrics>Take me along</lyrics>",
        "<lyrics>I'll meet you there</lyrics>",
        "<lyrics>Now we head for town</lyrics>",
    ]
    return Song(RunConfig([model, model], track="freeform"), ScriptedClient(replies)).run()


def test_prompt_discloses_originality_rule():
    spec = load_spec("two_voices")
    scenario = load_scenario("each_other")
    cfg = RunConfig(["a/one", "b/two"], track="freeform")
    cfg.validate(spec, scenario)
    prompt = system_prompt(spec, cfg, scenario, 1, spec.reference_text())
    assert f"{COPY_GRAM}-word" in prompt
    assert f"{COPY_SHARE:.0%}" in prompt


def test_study_report_uses_syllables_total_denominator_not_copy_checked():
    song = {
        "slug": "two_voices",
        "title": "Two Voices",
        "runs": [
            {"config": {"models": ["a/x", "a/x"]}, "usage": {"cost": 0.10},
             "spec_snapshot": {"generation_order": [], "sections": {}}, "parts": {}},
        ],
        "lb": {
            "table": [{
                "model": "a/x",
                "elo": 1000, "elo_lo": 950, "elo_hi": 1050,
                "metrics": {
                    "copied": 1,
                    "copy_checked": 5,
                    "syllables": {"passed": 8, "total": 10},
                },
            }],
        },
    }
    md = study_report.table([song])
    assert "| 80% | 20% |" in md


def test_blind_audit_select_and_report(tmp_path):
    study = tmp_path / "study"
    slug = "two_voices"
    jdir = study / "judging" / slug
    jdir.mkdir(parents=True)

    r1 = _make_run("a/m1", "The sky is bright")  # copies reference line -> higher flags
    r2 = _make_run("b/m2", "A moon stays high")  # clean
    r3 = _make_run("c/m3", "A star burns bright")  # clean
    r4 = _make_run("d/m4", "The sky is bright")  # copies reference line
    runs = {r["id"]: r for r in (r1, r2, r3, r4)}
    for r in runs.values():
        (jdir / f"{r['id']}.json").write_text(json.dumps(r))

    pairs = [[r1["id"], r2["id"]], [r2["id"], r3["id"]], [r3["id"], r4["id"]], [r1["id"], r4["id"]]]
    records = [
        {"a": r1["id"], "b": r2["id"], "score_a": 0.0, "consistent": True, "judge": "j/one", "known_cost": 0.04},
        {"a": r2["id"], "b": r3["id"], "score_a": 1.0, "consistent": True, "judge": "j/one", "known_cost": 0.04},
        {"a": r3["id"], "b": r4["id"], "score_a": 1.0, "consistent": True, "judge": "j/one", "known_cost": 0.04},
        {"a": r1["id"], "b": r4["id"], "score_a": 0.5, "consistent": False, "judge": "j/one", "known_cost": 0.04},
    ]
    (jdir / "leaderboard.json").write_text(json.dumps({
        "schedule": pairs, "records": records, "analysis": {"held_out_panel": True},
    }))
    (study / "plan.json").write_text(json.dumps({"songs": {slug: "dummy.yaml"}}))

    assert blind_audit.checker_flag_count(r1) > blind_audit.checker_flag_count(r2)

    balanced = blind_audit.select_pairs(study, per_song=2, mode="balanced", seed=0)
    assert len(balanced["items"]) == 2
    used = [rid for it in balanced["items"] for rid in it["display_order"]]
    assert len(set(used)) == 4

    top_delta = blind_audit.select_pairs(study, per_song=2, mode="top-delta", max_song_reuse=1, seed=0)
    assert len(top_delta["items"]) == 2
    assert all(it["checker_delta"] > 0 for it in top_delta["items"])

    # Dry-run ablation makes no API calls.
    mpath = tmp_path / "manifest.json"
    mpath.write_text(json.dumps(top_delta))
    assert blind_audit.main(["ablate", str(mpath), "--judge", "j/one"]) == 0

    # Report validates include_check_notes=False and matching hashes, rejecting baseline rows.
    ratings_path = tmp_path / "human.jsonl"
    ablation_path = tmp_path / "ablation.jsonl"
    rating_rows, abl_rows = [], []
    for it in top_delta["items"]:
        d0, d1 = it["display_order"]
        dirtier = d0 if it["checker_flags"][d0] > it["checker_flags"][d1] else d1
        rating_rows.append({
            "pair_id": it["pair_id"], "song": slug, "rater": "tester",
            "display_order": [d0, d1], "choice": "1" if dirtier == d0 else "2", "winner_id": dirtier,
        })
        a_id, b_id = sorted((d0, d1))
        pm = pair_models(runs[a_id], runs[b_id])
        ah = _judge_input_hash(runs[a_id], pm, verbatim=True, include_check_notes=False)
        bh = _judge_input_hash(runs[b_id], pm, verbatim=True, include_check_notes=False)
        abl_rows.append({
            "a": a_id, "b": b_id, "song": slug, "judge": "j/one", "judge_version": JUDGE_VERSION,
            "include_check_notes": False, "a_input_sha256": ah, "b_input_sha256": bh,
            "status": "resolved", "score_a": 1.0 if dirtier == a_id else 0.0, "consistent": True,
        })
    # Add one bogus baseline row (missing include_check_notes=False) to verify rejection.
    abl_rows.append({"a": r1["id"], "b": r2["id"], "judge": "j/one", "score_a": 0.0})
    ratings_path.write_text("\n".join(json.dumps(x) for x in rating_rows) + "\n")
    ablation_path.write_text("\n".join(json.dumps(x) for x in abl_rows) + "\n")

    rep = blind_audit.summarize_audit(top_delta, [ratings_path], [ablation_path])
    assert rep["invalid_ablation_rows"] == 1
    abl = rep["ablations"]["j/one"]
    assert abl["pairs"] == 2 and abl["changed"] == 2
    assert abl["score_toward_dirtier"] == 2 and abl["score_toward_cleaner"] == 0
    assert abl["winner_flips"] == 2 and abl["flip_toward_dirtier"] == 2
    assert abl["vs_human"]["tester"] == {"closer": 2, "farther": 0}
    assert abl["score_sign_test_p"] == 0.5
