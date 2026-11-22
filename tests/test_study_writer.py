import pytest

from scripts.study_writer import Journal
from weird_ai_bench.llm import Completion, LLMError, OutputLimitError


class Client:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.limits = []

    def complete(self, model, messages):
        self.limits.append(self.max_tokens)
        value = next(self.replies)
        if isinstance(value, Exception):
            raise value
        return Completion(value, model)


def test_replay_and_resume_recovery(tmp_path):
    exhausted = OutputLimitError("model", 48000, {"cost": 0.4})
    client = Client(["first", exhausted, LLMError("service offline")])
    path = tmp_path / "journal.json"
    writer = Journal(path, client, 96000)
    writer.complete("model", ["1"])
    with pytest.raises(LLMError, match="service offline"):
        writer.complete("model", ["2"])
    assert client.limits == [48000, 48000, 96000]

    later = Client(["second", "third"])
    writer = Journal(path, later, 96000)
    assert writer.complete("model", ["1"]).text == "first"
    assert writer.complete("model", ["2"]).text == "second"
    writer.complete("model", ["3"])
    assert later.limits == [96000, 48000]
    with pytest.raises(ValueError, match="mismatch"):
        Journal(path, later, 96000).complete("model", ["changed"])


def test_both_limits_exhausted_are_terminal(tmp_path):
    path = tmp_path / "journal.json"
    client = Client([OutputLimitError("model", cap, {}) for cap in (48000, 96000)])
    for _ in range(2):
        with pytest.raises(LLMError, match="no lyrics"):
            Journal(path, client, 96000).complete("model", ["same"])
    assert client.limits == [48000, 96000]
