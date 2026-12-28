"""Verify that model output readers require a completed assistant reply."""

import json

import pytest

from agent_result import cline_text, kimi_text
from live_claude_kimi_goose import answer


RECEIPT = "RECEIPT-0123456789abcdef"
CLAUDE_RESULT = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": RECEIPT,
}
KIMI_REPLY = {"role": "assistant", "content": RECEIPT}
KIMI_END = {"role": "meta", "type": "session.resume_hint"}
GOOSE_REPLY = {"role": "assistant", "content": [{"type": "text", "text": RECEIPT}]}


def stream(*events):
    return "\n".join(map(json.dumps, events)) + "\n"


def goose(*messages, status="completed"):
    return json.dumps({"metadata": {"status": status}, "messages": messages})


@pytest.mark.parametrize(
    ("host", "stdout"),
    [
        ("claude", json.dumps(CLAUDE_RESULT)),
        (
            "kimi",
            stream({"role": "tool", "content": "tool output"}, KIMI_REPLY, KIMI_END),
        ),
        ("goose", goose({"role": "user", "content": []}, GOOSE_REPLY)),
    ],
)
def test_reads_final_assistant_reply(host, stdout):
    assert answer(host, stdout) == RECEIPT


def test_shared_readers_return_raw_assistant_text():
    text = "Unvalidated assistant answer.\n"
    cline_result = {"type": "run_result", "finishReason": "completed", "text": text}
    assert cline_text(stream(cline_result)) == text
    assert kimi_text(stream({"role": "assistant", "content": text}, KIMI_END)) == text


@pytest.mark.parametrize(
    ("host", "stdout"),
    [
        ("claude", json.dumps({**CLAUDE_RESULT, "is_error": True})),
        ("claude", json.dumps(CLAUDE_RESULT) + "\n{}"),
        ("kimi", stream(KIMI_REPLY)),
        ("kimi", stream(KIMI_REPLY, {"role": "tool", "content": RECEIPT}, KIMI_END)),
        ("kimi", stream(KIMI_REPLY, KIMI_END, KIMI_REPLY)),
        ("goose", goose(GOOSE_REPLY, status="error")),
        ("goose", goose(GOOSE_REPLY, {**GOOSE_REPLY, "role": "user"})),
        (
            "goose",
            goose({**GOOSE_REPLY, "metadata": {"outputTokenLimitReached": True}}),
        ),
        (
            "goose",
            goose(
                {
                    **GOOSE_REPLY,
                    "content": [*GOOSE_REPLY["content"], {"type": "toolRequest"}],
                }
            ),
        ),
    ],
)
def test_rejects_errors_truncated_runs_and_tool_output(host, stdout):
    with pytest.raises(ValueError):
        answer(host, stdout)
