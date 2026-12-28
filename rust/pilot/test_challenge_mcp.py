"""MCP protocol checks with a real Rust PTY, without any provider or SDK."""

import json
from pathlib import Path
import re
import select
import subprocess
import sys

from adoption import environment, evaluate, trial
from challenge_mcp import Challenge
from sandbox import RUST


PACKAGE = RUST.parent if (RUST.parent / "install.sh").exists() else None


def test_stdio_lifecycle_and_limits():
    with trial("codex", PACKAGE) as project:
        script = Path(__file__).with_name("challenge_mcp.py").resolve()
        with subprocess.Popen(
            [sys.executable, "-B", script, project],
            cwd=project,
            env=environment(project.parent),
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proc:

            def send(method, params=None, *, notify=False):
                body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
                if not notify:
                    body["id"] = "client-1"
                proc.stdin.write(json.dumps(body) + "\n")
                proc.stdin.flush()
                if not notify:
                    assert select.select([proc.stdout], [], [], 10)[0]
                    response = json.loads(proc.stdout.readline())
                    assert response["id"] == "client-1"
                    return response

            def tool(name, reject=False, **arguments):
                response = send(
                    "tools/call", {"name": "latch_" + name, "arguments": arguments}
                )["result"]
                assert response["isError"] is reject
                return json.loads(response["content"][0]["text"])

            try:
                assert send("tools/list")["error"]["code"] == -32600
                init = send("initialize", {"protocolVersion": "2025-06-18"})
                assert init["result"]["protocolVersion"] == "2025-06-18"
                send("notifications/initialized", notify=True)
                assert send("ping")["result"] == {}
                assert len(send("tools/list")["result"]["tools"]) == 6
                assert (
                    send("tools/call", {"name": "latch_stop"})["error"]["code"]
                    == -32602
                )
                tool("run", reject=True)
                assert tool("doctor")["daemon"] == "rust"
                tool("run", reject=True, command="other")
                tool("run", reject=True, cwd="/")
                start = tool("run")
                sid = start["session_id"]
                digits = start["output"].split()[1]
                other = "00000000" if sid != "00000000" else "11111111"
                tool("send", reject=True, session_id=other, digits=digits)
                tool("send", reject=True, session_id=sid, digits=digits + "\n")
                tool("send", session_id=sid, digits=digits)
                reply = tool("expect", session_id=sid)
                answer = re.search("RECEIPT-[0-9a-f]{16}", reply["output"])[0]
                tool("kill", session_id=sid)
                assert tool("sessions")["sessions"] == []
                tool("doctor", reject=True)
                assert evaluate(project, answer) == "passed"
            finally:
                proc.stdin.close()
                assert proc.wait(timeout=5) == 0
                assert not proc.stderr.read()
    assert not project.parent.exists()


def test_notifications_cannot_advance_trial(tmp_path):
    service = Challenge(tmp_path)
    assert (
        service.dispatch(
            {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "params": {"name": "latch_doctor"},
            }
        )
        is None
    )
    assert service.index == 0
    assert service.dispatch([])["error"]["code"] == -32600


def test_operator_approval_and_final_message(monkeypatch):
    import io
    from types import SimpleNamespace

    import codex_trial

    def replay(server="latch_trial", decision="n", status="completed"):
        approval = {
            "id": 10,
            "method": "mcpServer/elicitation/request",
            "params": {
                "threadId": "t",
                "serverName": server,
                "mode": "form",
                "message": "Test request",
            },
        }
        messages = [
            {"id": 1, "result": {}},
            {"id": 2, "result": {"thread": {"id": "t"}}},
            {"id": 3, "result": {}},
            approval,
            {
                "method": "item/completed",
                "params": {
                    "threadId": "t",
                    "item": {
                        "type": "agentMessage",
                        "phase": "commentary",
                        "text": "wrong",
                    },
                },
            },
            {
                "method": "item/completed",
                "params": {
                    "threadId": "t",
                    "item": {
                        "type": "agentMessage",
                        "phase": "final_answer",
                        "text": "answer",
                    },
                },
            },
            {
                "method": "turn/completed",
                "params": {"threadId": "t", "turn": {"status": status}},
            },
        ]
        source = io.BytesIO(b"".join(json.dumps(v).encode() + b"\n" for v in messages))
        sink = io.BytesIO()
        proc = SimpleNamespace(stdout=source, stdin=sink)
        monkeypatch.setattr(
            codex_trial.select, "select", lambda *args: ([source], [], [])
        )
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
        monkeypatch.setattr("builtins.input", lambda _: decision)
        answer = codex_trial.conversation(proc, "/tmp")
        sent = list(map(json.loads, sink.getvalue().splitlines()))
        assert sent[2]["params"]["sandbox"] == "workspace-write"
        assert sent[2]["params"]["ephemeral"] is True
        return answer, [x["result"]["action"] for x in sent if "result" in x]

    assert replay() == (None, ["decline"])
    assert replay(server="other", decision="y") == (None, [])
    assert replay(decision="y", status="failed") == (None, ["accept"])
    assert replay(decision="y") == ("answer", ["accept"])
