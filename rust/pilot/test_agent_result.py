"""Exercise Cline's receipt parser with synthetic JSONL."""

import json

import pytest

from agent_result import cline_answer, kimi_answer


RECEIPT = "RECEIPT-0123456789abcdef"
OTHER_RECEIPT = "RECEIPT-fedcba9876543210"
TOOL_EVENT = {
    "type": "agent_event",
    "event": {"type": "tool_result", "text": f"FINAL: {OTHER_RECEIPT}"},
}


def stream(*events):
    return "".join(json.dumps(event) + "\n" for event in events)


def result(text, finish_reason="completed"):
    return {"type": "run_result", "finishReason": finish_reason, "text": text}


def test_reads_only_the_completed_run_result():
    stdout = stream(
        {"type": "run_start"},
        TOOL_EVENT,
        result(f"Observed {RECEIPT}.\nClosed the session.\nFINAL: {RECEIPT}\n\n"),
    )
    assert cline_answer(stdout) == RECEIPT


def test_accepts_a_single_bare_receipt():
    assert cline_answer(stream(result(f"\r\n{RECEIPT}\r\n"))) == RECEIPT


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("All operations succeeded.", id="assertion-without-receipt"),
        pytest.param(f"Observed {RECEIPT}.", id="receipt-mentioned-in-prose"),
        pytest.param(f"Command output:\n{RECEIPT}", id="unmarked-multiline-answer"),
        pytest.param(f"{RECEIPT}\n{RECEIPT}", id="unmarked-repetition"),
        pytest.param(f"FINAL: {RECEIPT}\nDone.", id="text-after-marker"),
        pytest.param(f"FINAL: {RECEIPT}\nFINAL: {RECEIPT}", id="repeated-marker"),
        pytest.param(f"Observed {OTHER_RECEIPT}.\nFINAL: {RECEIPT}", id="conflict"),
        pytest.param(
            f"{OTHER_RECEIPT.upper()}\nFINAL: {RECEIPT}", id="uppercase-conflict"
        ),
        pytest.param(f"FINAL: {RECEIPT.upper()}", id="uppercase-final-token"),
        pytest.param(f"FINAL: {RECEIPT}0", id="overlong-final-token"),
        pytest.param(f"FINAL: {RECEIPT[:-1]}", id="short-final-token"),
        pytest.param(f"FINAL: {RECEIPT} ", id="trailing-space"),
        pytest.param(f"> FINAL: {RECEIPT}", id="quoted-marker"),
        pytest.param(f"```\nFINAL: {RECEIPT}\n```", id="fenced-marker"),
        pytest.param(f"```\nFINAL: {RECEIPT}", id="unclosed-fence"),
        pytest.param(f"Commentary\rFINAL: {RECEIPT}", id="carriage-return"),
        pytest.param(f"Commentary\u2028FINAL: {RECEIPT}", id="unicode-line-separator"),
        pytest.param(None, id="missing-text"),
    ],
)
def test_rejects_invalid_answer_text(text):
    with pytest.raises(ValueError, match=r"^Invalid agent run result$"):
        cline_answer(stream(result(text)))


@pytest.mark.parametrize(
    "stdout",
    [
        pytest.param("", id="empty-output"),
        pytest.param(stream(TOOL_EVENT), id="tool-only"),
        pytest.param(stream(result(RECEIPT, "aborted")), id="aborted-result"),
        pytest.param(stream(result(RECEIPT, "error")), id="failed-result"),
        pytest.param(
            stream({"type": "run_result", "text": RECEIPT}), id="missing-status"
        ),
        pytest.param(
            stream({"type": "run_abort_requested"}, result(RECEIPT)),
            id="abort-requested",
        ),
        pytest.param(
            stream(result(RECEIPT), {"type": "run_aborted"}), id="abort-after-result"
        ),
        pytest.param(
            stream(result(RECEIPT), result(RECEIPT)), id="duplicate-run-result"
        ),
        pytest.param(stream(result(RECEIPT), TOOL_EVENT), id="nonterminal-run-result"),
        pytest.param("private data\n" + stream(result(RECEIPT)), id="malformed-jsonl"),
        pytest.param(stream([], result(RECEIPT)), id="nonobject-event"),
        pytest.param(stream({}, result(RECEIPT)), id="missing-event-type"),
        pytest.param(
            '{"type":"agent_event","event":{"bad":NaN}}\n' + stream(result(RECEIPT)),
            id="non-json-constant",
        ),
        pytest.param(
            '{"type":"agent_event","type":"run_result","finishReason":"completed",'
            f'"text":"{RECEIPT}"}}\n',
            id="duplicate-json-key",
        ),
    ],
)
def test_rejects_invalid_stream(stdout):
    with pytest.raises(ValueError, match=r"^Invalid agent run result$"):
        cline_answer(stdout)


HINT = {"role": "meta", "type": "session.resume_hint", "content": OTHER_RECEIPT}
ANSWER = {"role": "assistant", "content": f"FINAL: {RECEIPT}"}
TOOL = {"role": "tool", "content": RECEIPT}


def test_kimi_uses_assistant_text_before_resume_hint():
    stdout = stream(
        {"role": "meta", "type": "system.version"},
        {"role": "assistant", "tool_calls": [{"name": "shell"}]},
        TOOL,
        ANSWER,
        HINT,
    )
    assert kimi_answer(stdout) == RECEIPT


@pytest.mark.parametrize(
    "messages",
    [
        [TOOL, HINT],
        [ANSWER, TOOL, HINT],
        [ANSWER],
        [ANSWER, ANSWER, HINT],
        [ANSWER, HINT, TOOL],
        [ANSWER, {"role": "meta", "type": "error"}, HINT],
        [{"role": "assistant", "tool_calls": [{}], "content": RECEIPT}, HINT],
        [{"role": "assistant", "content": f"{OTHER_RECEIPT}\nFINAL: {RECEIPT}"}, HINT],
    ],
)
def test_rejects_incomplete_or_ambiguous_kimi(messages):
    with pytest.raises(ValueError):
        kimi_answer(stream(*messages))
