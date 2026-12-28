"""Check the three host result readers without calling a model."""

import json

import pytest

from live_kilo_opencode_cline import answer


def _output(*events):
    return "\n".join(json.dumps(event) for event in events)


def _part(kind, message_id, **fields):
    return {"type": kind, "part": {"messageID": message_id, **fields}}


@pytest.mark.parametrize("host", ["kilo", "opencode"])
def test_terminal_assistant_step(host):
    assert (
        answer(
            host,
            _output(
                _part("text", "first", text="Interim assistant text"),
                _part("tool_use", "first", state={"output": "Receipt from the tool"}),
                _part("step_finish", "first", reason="tool-calls"),
                _part("step_start", "second"),
                _part("text", "second", text="Final assistant text"),
                _part("step_finish", "second", reason="stop"),
            ),
        )
        == "Final assistant text"
    )


@pytest.mark.parametrize(
    "suffix",
    [
        [],
        [_part("step_finish", "message", reason="length")],
        [_part("step_finish", "message", reason="stop"), {"type": "error"}],
        [_part("step_finish", "message", reason="stop"), _part("step_start", "later")],
        [
            _part("step_finish", "message", reason="stop"),
            _part("text", "message", text="Late answer"),
        ],
        [
            _part("step_finish", "message", reason="stop"),
            _part("text", "later", text="Another answer"),
            _part("step_finish", "later", reason="stop"),
        ],
    ],
)
def test_incomplete_or_failed_assistant_step(suffix):
    with pytest.raises(ValueError):
        answer("kilo", _output(_part("text", "message", text="A receipt"), *suffix))


def test_cline_requires_a_terminal_completed_result():
    result = {"type": "run_result", "finishReason": "completed", "text": "Final answer"}
    assert answer(
        "cline", _output({"type": "text", "text": "Tool output"}, result)
    ) == ("Final answer")
    with pytest.raises(ValueError):
        answer("cline", _output(result, result))
