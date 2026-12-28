"""Read the final agent reply from Cline and Kimi JSONL output."""

import json
import re


_ERROR = "Invalid agent run result"
_RECEIPT = r"RECEIPT-[0-9a-f]{16}"
_FINAL_LINE = re.compile(rf"(FINAL: )?({_RECEIPT})")
_MENTION = re.compile(rf"(?<!\w){_RECEIPT}(?!\w)", re.ASCII | re.IGNORECASE)


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(_ERROR)
        obj[key] = value
    return obj


def _invalid_constant(_):
    raise ValueError(_ERROR)


def _events(stdout):
    for line in stdout.split("\n"):
        if not line.strip(" \t\r"):
            continue
        try:
            event = json.loads(
                line, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
            )
        except (ValueError, RecursionError):
            raise ValueError(_ERROR) from None
        if not isinstance(event, dict):
            raise ValueError(_ERROR)
        yield event


def cline_text(stdout: str) -> str:
    """Read exactly one completed, terminal Cline result."""
    result = None
    for event in _events(stdout):
        if result is not None:
            raise ValueError(_ERROR)
        kind = event.get("type")
        if not isinstance(kind, str) or not kind:
            raise ValueError(_ERROR)
        if kind in {"error", "run_abort_requested", "run_aborted"}:
            raise ValueError(_ERROR)
        if kind == "run_result":
            result = event

    if result is None or result.get("finishReason") != "completed":
        raise ValueError(_ERROR)
    text = result.get("text")
    if not isinstance(text, str):
        raise ValueError(_ERROR)
    return text


def kimi_text(stdout: str) -> str:
    """Kimi appends a resume hint to the final assistant message."""
    answer = None
    ended = False
    for event in _events(stdout):
        role = event.get("role")
        if ended:
            raise ValueError(_ERROR)
        if role == "meta":
            kind = event.get("type")
            if kind == "session.resume_hint":
                ended = True
            elif kind not in ("system.version", "turn.step.retrying"):
                raise ValueError(_ERROR)
        elif role == "tool" or (role == "assistant" and event.get("tool_calls")):
            answer = None
        elif role == "assistant":
            if answer is not None:
                raise ValueError(_ERROR)
            answer = event.get("content")
        else:
            raise ValueError(_ERROR)
    if not ended or not isinstance(answer, str):
        raise ValueError(_ERROR)
    return answer


def cline_answer(stdout: str) -> str:
    return _receipt(cline_text(stdout))


def kimi_answer(stdout: str) -> str:
    return _receipt(kimi_text(stdout))


def _receipt(answer):
    if not isinstance(answer, str):
        raise ValueError(_ERROR)
    lines = [
        line for line in answer.replace("\r\n", "\n").split("\n") if line.strip(" \t")
    ]
    if not lines:
        raise ValueError(_ERROR)
    match = _FINAL_LINE.fullmatch(lines[-1])
    if match is None or (len(lines) > 1 and match[1] is None):
        raise ValueError(_ERROR)
    # Require the final marker to appear once outside Markdown fences.
    if any(
        line.lstrip(" \t").startswith(("FINAL:", "```", "~~~")) for line in lines[:-1]
    ):
        raise ValueError(_ERROR)
    receipt = match[2]
    if any(mention[0] != receipt for mention in _MENTION.finditer(answer)):
        raise ValueError(_ERROR)
    return receipt
