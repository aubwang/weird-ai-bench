"""Checkpoint paid completions before returning them to the freeform study runner."""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from weird_ai_bench.cli import _common, _config
from weird_ai_bench.llm import Completion, LLMError, OpenRouterClient, OutputLimitError
from weird_ai_bench.orchestrate import Song, save
from weird_ai_bench.prompts import parse_lyrics


def fingerprint(model, messages):
    return hashlib.sha256(json.dumps([model, messages], sort_keys=True).encode()).hexdigest()


class Journal:
    def __init__(self, path, client, limit):
        self.path = path
        self.client = client
        self.limit = limit
        self.index = 0
        self.rows = json.loads(path.read_text()) if path.exists() else []

    def flush(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.rows))
        tmp.replace(self.path)

    def complete(self, model, messages):
        key = fingerprint(model, messages)
        if self.index == len(self.rows):
            self.rows.append({"prompt": key, "limits_hit": []})
        row = self.rows[self.index]
        if row["prompt"] != key:
            raise ValueError("checkpoint prompt mismatch")
        self.index += 1
        if "response" in row:
            return Completion(**row["response"])
        for cap in (48000, self.limit):
            if any(a["limit"] == cap for a in row["limits_hit"]):
                continue
            self.client.max_tokens = cap
            try:
                reply = self.client.complete(model, messages)
            except OutputLimitError as exc:
                usage = exc.usage
            else:
                if reply.raw_finish != "length" or parse_lyrics(reply.text):
                    row.update(response=asdict(reply), limit=cap)
                    self.flush()
                    return reply
                usage = {"cost": reply.cost, "prompt_tokens": reply.prompt_tokens,
                         "completion_tokens": reply.completion_tokens}
            row["limits_hit"].append({"limit": cap, "usage": usage})
            self.flush()
        raise LLMError(f"{model}: no lyrics after {self.limit}-token recovery", kind="model")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", action="append", required=True)
    parser.add_argument("--persona", action="append")
    parser.add_argument("--recovery-limit", type=int, required=True)
    _common(parser)
    args = parser.parse_args()
    cfg = _config(args)
    assert cfg.track == "freeform" and cfg.max_tokens == 48000 and args.recovery_limit > cfg.max_tokens
    path = Path(args.out) / "checkpoint" / "turns.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    client = OpenRouterClient(effort=cfg.effort, temperature=cfg.temperature, seed=cfg.seed,
                              max_tokens=cfg.max_tokens, timeout_s=2400)
    journal = Journal(path, client, args.recovery_limit)
    song = Song(cfg, journal)
    song.log = lambda message: print(message, flush=True)
    try:
        result = song.run()
    except LLMError as exc:
        result = song.failed_result(str(exc), exc.kind)
    finally:
        client._http.close()
    hits = [a for row in journal.rows for a in row["limits_hit"]]
    result["recovery"] = {"max_tokens": args.recovery_limit, "exhausted_calls": hits,
                          "recovery_turns": [i+1 for i, row in enumerate(journal.rows) if row["limits_hit"]]}
    for a in hits:
        usage = a["usage"]
        result["usage"]["cost"] += usage.get("cost") or 0
        result["usage"]["calls"] += 1
        for k in ("prompt_tokens", "completion_tokens"):
            result["usage"][k] += usage.get(k) or 0
        reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        if reasoning is None:
            result["usage"]["reasoning_unreported_calls"] += 1
        else:
            result["usage"]["reasoning_tokens"] += reasoning
    save(result, args.out)


if __name__ == "__main__":
    main()
