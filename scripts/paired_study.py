"""Run a frozen self-duet study from a private plan. The default action makes no API calls."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from weird_ai_bench.leaderboard import failure_kind, load_runs, pair_key
from weird_ai_bench.llm import family


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_command(folder, plan, slot, preview=False):
    name, model = slot["song"], slot["model"]
    args = [sys.executable, "-m", "weird_ai_bench", "run",
            "--spec", str(folder / plan["songs"][name]), "--scenario", str(folder / plan["scenario"]),
            "--model", model, "--model", model, *plan["writer_args"],
            "--out", str(folder / "outputs" / slot["id"])]
    if plan.get("recovery_limit") and not preview:
        args = [sys.executable, str(ROOT / "scripts/study_writer.py"), "--recovery-limit",
                str(plan["recovery_limit"]), *args[4:]]
    return args + ["--dry-run"] if preview else args


def validate(plan, folder):
    for file, expected in plan["hashes"].items():
        if sha256(folder / file) != expected:
            raise ValueError(f"frozen input changed: {file}")
    for file, expected in plan["code_hashes"].items():
        if sha256(ROOT / file) != expected:
            raise ValueError(f"frozen code changed: {file}")
    slots = {s["id"]: s for s in plan["slots"]}
    assert len(slots) == len(plan["slots"])
    judges = plan["judges"]
    assert len({family(j) for j in judges}) == 2
    assert not {family(s["model"]) for s in slots.values()} & {family(j) for j in judges}
    for song in plan["songs"]:
        group = [p for p in plan["pairs"] if slots[p["a"]]["song"] == song]
        ids = [s["id"] for s in slots.values() if s["song"] == song]
        assert len({frozenset((p["a"], p["b"])) for p in group}) == len(group)
        counts = Counter(i for p in group for i in (p["a"], p["b"]))
        assert counts == Counter({i: 4 for i in ids})
        opponents = {i: set() for i in ids}
        for p in group:
            a, b = slots[p["a"]], slots[p["b"]]
            assert a["song"] == b["song"] and a["model"] != b["model"]
            opponents[a["id"]].add(b["model"])
            opponents[b["id"]].add(a["model"])
            assert p["judges"] in (judges[:1], judges)
        assert all(len(ms) == 4 for ms in opponents.values())
        assert sum(p["judges"] == judges for p in group) == round(len(group) / 4)


def completed(folder, slot):
    paths = sorted((folder / "outputs" / slot["id"]).glob("*.json"))
    # Never silently replace a paid but unreadable result.
    runs = load_runs([str(p) for p in paths])
    if len(runs) != len(paths):
        raise ValueError(f"unreadable run in {slot['id']}")
    valid = [r for r in runs if failure_kind(r) != "provider"]
    if len(valid) > 1:
        raise ValueError(f"multiple completed attempts for {slot['id']}")
    return valid[0] if valid else None


def write_slot(folder, plan, slot):
    if completed(folder, slot):
        return True
    directory = folder / "outputs" / slot["id"]
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "writer.log").open("a") as log:
        subprocess.run(write_command(folder, plan, slot), cwd=ROOT, stdout=log, stderr=log)
    run = completed(folder, slot)
    status = (failure_kind(run) or "complete") if run else "unresolved"
    print(slot["id"], status, flush=True)
    return bool(run)


def judge(folder, plan):
    runs = {s["id"]: completed(folder, s) for s in plan["slots"]}
    if not all(runs.values()):
        raise ValueError("writing must finish before judging")
    for song in plan["songs"]:
        directory = folder / "judging" / song
        directory.mkdir(parents=True, exist_ok=True)
        ids = [s["id"] for s in plan["slots"] if s["song"] == song]
        if plan.get("quality_completed_only"):
            ids = [i for i in ids if not failure_kind(runs[i])]
        pairs, panels = [], {}
        for p in plan["pairs"]:
            if p["a"] in ids and p["b"] in ids:
                a, b = runs[p["a"]]["id"], runs[p["b"]]["id"]
                pairs.append([a, b])
                panels[pair_key(a, b)] = p["judges"]
        # One directory per comparison group also isolates its verdict cache.
        for i in ids:
            path = Path(runs[i]["_path"]).resolve()
            link = directory / path.name
            if not link.exists():
                link.symlink_to(path)
        schedule = directory / "schedule.json"
        schedule.write_text(json.dumps({"pairs": pairs, "judges": panels}, indent=2))
        result = directory / "leaderboard.json"
        cmd = [sys.executable, "-m", "weird_ai_bench", "leaderboard", str(directory),
               "--held-out-panel", "--schedule", str(schedule), "--max-pairs", str(len(pairs)),
               "--bootstrap", "1000", "--json-out", str(result)]
        for model in plan["judges"]:
            cmd.extend(["--judge", model])
        subprocess.run(cmd, cwd=ROOT, check=True)
        data = json.loads(result.read_text())
        missing = any(j["resolved"] != j["scheduled"] for j in data["by_judge"].values())
        if missing or data["skipped_pairs"] or data["pairs"] != len(pairs):
            raise ValueError(f"{song} has unresolved comparisons; inspect {result}")


@contextmanager
def study_lock(folder):
    with (folder / ".launch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("stage", choices=["check", "batch-one", "remaining", "judge"],
                        nargs="?", default="check")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    folder = args.plan.resolve().parent
    plan = json.loads(args.plan.read_text())
    validate(plan, folder)
    slots = plan["slots"]
    if args.stage == "check":
        for slot in slots:
            if slot["sample"] == 1:
                dest = folder / "prompts" / (slot["id"] + ".txt")
                dest.parent.mkdir(exist_ok=True)
                with dest.open("w") as fh:
                    subprocess.run(write_command(folder, plan, slot, preview=True),
                                   cwd=ROOT, stdout=fh, check=True)
        print(f"Verified {len(slots)} slots, {len(plan['pairs'])} pairs, "
              f"{sum(len(p['judges']) * 2 for p in plan['pairs'])} scheduled judge calls.")
        return
    with study_lock(folder):
        if args.stage == "judge":
            judge(folder, plan)
            return
        first = [s for s in slots if s["sample"] == 1]
        if args.stage == "remaining" and not all(completed(folder, s) for s in first):
            raise ValueError("finish the first batch before continuing")
        batch = first if args.stage == "batch-one" else [s for s in slots if s["sample"] > 1]
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            results = list(pool.map(lambda s: write_slot(folder, plan, s), batch))
        if not all(results):
            raise SystemExit("incomplete writing slots; inspect writer logs before resuming")
        cost = sum(completed(folder, s)["usage"]["cost"] for s in batch)
        print(f"Completed {len(batch)} slots; saved non-provider runs report ${cost:.2f}.")


if __name__ == "__main__":
    main()
