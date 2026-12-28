"""Run one Cline model turn with an ACP policy for the fixed PTY exercise."""

import json
from pathlib import Path
import re
import subprocess
import sys


def valid_arguments(name, step, args):
    """Check the same challenge arguments before ACP approval and during replay."""
    if not isinstance(args, dict):
        return False
    if name == "run":
        return args == {"program": "challenge"}
    if name in {"doctor", "sessions"}:
        return args == {}
    sid = args.get("session_id")
    if not isinstance(sid, str) or not re.fullmatch("[a-f0-9]{32}", sid):
        return False
    if name == "send":
        return (
            set(args) == {"session_id", "text"}
            and isinstance(args["text"], str)
            and re.fullmatch("confirm [a-f0-9]{8}", args["text"]) is not None
        )
    if name == "expect":
        pattern = "CHALLENGE [0-9a-f]{8}" if step == 2 else "RECEIPT-[0-9a-f]{16}"
        timeout = args.get("timeout_ms", 5000)
        return (
            args.get("pattern") == pattern
            and set(args) <= {"session_id", "pattern", "timeout_ms"}
            and type(timeout) is int
            and 1 <= timeout <= 30000
        )
    return name in {"output", "kill"} and set(args) == {"session_id"}


def permission(params, session, step, order):
    """Only one-time decisions for expected native calls in this session."""
    if params.get("sessionId") != session or step >= len(order):
        raise ValueError("Unexpected request")
    tool = params["toolCall"]
    name = order[step]
    if tool["title"].partition(":")[0] != f"latch_native__latch_{name}":
        raise ValueError("Unexpected tool")
    if not valid_arguments(name, step, tool["rawInput"]):
        raise ValueError("Unexpected input")
    (once,) = [
        opt["optionId"] for opt in params["options"] if opt["kind"] == "allow_once"
    ]
    return {"outcome": {"outcome": "selected", "optionId": once}}


def turn(proc, task, order):
    def send(**message):
        print(json.dumps({"jsonrpc": "2.0", **message}), file=proc.stdin, flush=True)

    session = None
    step = 0
    chunks = []

    def request(number, method, **params):
        nonlocal step
        send(id=number, method=method, params=params)
        for line in proc.stdout:
            msg = json.loads(line)
            if "method" not in msg:
                if msg["id"] != number or "error" in msg:
                    raise ValueError("ACP error")
                return msg["result"]
            data = msg.get("params", {})
            if "id" in msg:
                if not session or msg["method"] != "session/request_permission":
                    raise ValueError("Unexpected ACP request")
                decision = permission(data, session, step, order)
                send(id=msg["id"], result=decision)
                step += 1
            elif (
                session
                and msg["method"] == "session/update"
                and data["sessionId"] == session
            ):
                update = data["update"]
                if (
                    step == len(order)
                    and update["sessionUpdate"] == "agent_message_chunk"
                ):
                    chunks.append(update["content"]["text"])
        raise ValueError("Incomplete ACP turn")

    request(1, "initialize", protocolVersion=1, clientCapabilities={})
    session = request(2, "session/new", cwd=str(Path.cwd()), mcpServers=[])["sessionId"]
    result = request(
        3, "session/prompt", sessionId=session, prompt=[{"type": "text", "text": task}]
    )
    if result["stopReason"] != "end_turn" or step != len(order) or not chunks:
        raise ValueError("Incomplete challenge")
    return "".join(chunks)


if __name__ == "__main__":
    exe, data, task, *order = sys.argv[1:]
    with subprocess.Popen(
        [exe, "--acp", "--data-dir", data],
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        try:
            print(turn(proc, task, order))
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
    raise SystemExit(proc.returncode)
