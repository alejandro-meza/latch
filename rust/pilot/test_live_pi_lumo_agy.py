"""Check the adapters' final-response parsing with synthetic output."""

import json

import pytest

from live_pi_lumo_agy import answer


def message(role, stop_reason, text):
    return {
        "type": "message_end",
        "message": {
            "role": role,
            "stopReason": stop_reason,
            "content": [{"type": "text", "text": text}],
        },
    }


def stream(*records):
    return "\n".join(json.dumps(record, ensure_ascii=False) for record in records)


def test_pi_reads_only_its_final_assistant_message():
    stdout = stream(
        message("assistant", "toolUse", "intermediate text"),
        message("toolResult", "stop", "tool output"),
        message("assistant", "stop", "final\u2028answer"),
        {"type": "agent_settled", "aborted": False},
    )
    assert answer("pi", stdout) == "final\u2028answer"


@pytest.mark.parametrize("aborted", [True, None])
def test_pi_rejects_an_unsettled_or_aborted_turn(aborted):
    stdout = stream(
        message("assistant", "stop", "partial text"),
        {"type": "agent_settled", "aborted": aborted},
    )
    with pytest.raises(ValueError):
        answer("pi", stdout)
    with pytest.raises(ValueError):
        answer("pi", stdout + '\n{"type":"agent_settled","aborted":false}')


@pytest.mark.parametrize(
    ("host", "output"),
    [
        ("lumo", {"ok": False, "text": "partial text"}),
        ("agy", {"status": "ERROR", "response": "partial text"}),
        ("agy", {"status": "SUCCESS", "response": "partial text", "error": "failed"}),
    ],
)
def test_rejects_failed_json_results(host, output):
    with pytest.raises(ValueError):
        answer(host, json.dumps(output))


@pytest.mark.parametrize(
    ("host", "output"),
    [
        ("lumo", {"ok": True, "text": "final answer\n"}),
        ("agy", {"status": "SUCCESS", "response": "final answer\n"}),
    ],
)
def test_reads_successful_json_results(host, output):
    assert answer(host, json.dumps(output)) == "final answer"
