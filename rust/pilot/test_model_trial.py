"""Offline checks for model attribution, using the real Rust PTY server."""

import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest

from model_trial import Trial, main, run, verify
from test_native_mcp import StdioClient


@pytest.fixture
def trial():
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        yield Trial("codex", Path(tmp), Path("/usr/bin/python3"))


def register(t):
    return t.register(t.home / ".codex/config.toml")


def test_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["model_trial.py", "codex"])
    with pytest.raises(SystemExit) as result:
        main()
    assert result.value.code == 2


def test_private_registration(trial):
    with pytest.raises(ValueError):
        trial.register(trial.home / "../real")
    assert not trial.registered
    assert "latch_native" in register(trial).read_text()
    assert not {"TMUX", "TMUX_PANE", "OPENROUTER_API_KEY"} & trial.env.keys()
    assert trial.home == Path(trial.env["HOME"])
    assert trial.root == Path(trial.env["TMUX_TMPDIR"]).parent
    assert not trial.mounts


def test_refresh_scope(trial, monkeypatch):
    source = trial.root / "user"
    (source / ".kimi-code/credentials").mkdir(parents=True)
    (source / ".kimi-code/config.toml").touch()
    monkeypatch.setenv("HOME", str(source))
    trial.host = "kimi"
    trial.mount(".kimi-code/credentials")
    assert trial.mounts[-3] == "--ro-bind"
    trial.kimi_refresh = True
    trial.mount(".kimi-code/credentials")
    assert trial.mounts[-3] == "--bind"
    trial.mount(".kimi-code/config.toml")
    assert trial.mounts[-3] == "--ro-bind"


@pytest.fixture
def observed(trial):
    register(trial)
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(
            [trial.root / "relay", "mcp", "--config", trial.policy],
            cwd=trial.work,
            env=trial.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
        ) as proc,
    ):
        client = StdioClient(proc, errors)
        try:
            client.initialize()
            client.tool("doctor")
            sid = client.launch("challenge")
            pin = client.tool(
                "expect", session_id=sid, pattern="CHALLENGE [0-9a-f]{8}"
            )["output"].split()[1]
            client.tool("send", session_id=sid, text="confirm " + pin)
            answer = client.tool(
                "expect", session_id=sid, pattern="RECEIPT-[0-9a-f]{16}"
            )["output"].split()[-1]
            client.tool("output", session_id=sid)
            client.tool("kill", session_id=sid)
            client.tool("sessions")
        finally:
            proc.stdin.close()
            assert proc.wait(timeout=5) == 0
    (log,) = trial.logs.iterdir()
    return [json.loads(line) for line in log.read_text().splitlines()], answer


def test_native_receipt_and_rejections(observed):
    events, answer = observed
    assert verify(events, answer)
    assert not verify(events, answer.replace("RECEIPT-", "bad-"))
    assert not verify(events, "tool: " + answer)
    assert not verify(events[:1], answer)
    assert not verify(events[1:], answer)
    for i in range(1, len(events)):
        assert not verify(events[:i] + events[i + 1 :], answer)
    for index, field, value in [
        (2, 1, "another_request"),
        (3, 2, "latch_send"),
        (5, 3, {**events[5][3], "pattern": ".*"}),
        (9, 3, {**events[9][3], "pattern": "CHALLENGE [0-9a-f]{8}"}),
        (6, 2, None),
        (7, 3, {"session_id": "other", "text": events[7][3]["text"]}),
        (7, 3, {**events[7][3], "text": "wrong"}),
        (8, 2, {"code": "timeout"}),
        (10, 2, {**events[10][2], "session_id": "other"}),
        (12, 2, {**events[12][2], "output": answer}),
        (16, 2, {"sessions": [{}]}),
    ]:
        changed = copy.deepcopy(events)
        changed[index][field] = value
        assert not verify(changed, answer)


@pytest.mark.parametrize(
    "code,status",
    [
        ("import sys;print('private');sys.exit(1)", "client_error"),
        ("print('RECEIPT-0123456789abcdef')", "incomplete"),
        ("import time;time.sleep(30)", "timeout"),
    ],
)
def test_sandbox_failure_does_not_leak(trial, code, status):
    if not shutil.which("bwrap"):
        pytest.skip("Optional Linux model sandbox unavailable")

    def configure(t):
        register(t)
        return [t.exe, "-c", code]

    result = run(trial, configure, lambda host, stdout: stdout, timeout=1)
    assert result == {"connected": False, "calls": 0, "result": status}


@pytest.mark.parametrize("status", ["timeout", "client_error", "incomplete"])
@pytest.mark.parametrize("damage", ['["result",', "[]"])
def test_damaged_trace_cannot_override_process_status(
    trial, observed, monkeypatch, status, damage
):
    _, answer = observed
    (log,) = trial.logs.iterdir()
    with log.open("a") as trace:
        trace.write(damage)

    def finish(*args, **kwargs):
        if status == "timeout":
            raise subprocess.TimeoutExpired([], 1)
        code = 1 if status == "client_error" else 0
        return subprocess.CompletedProcess([], code, stdout=answer.encode())

    monkeypatch.setattr(subprocess, "run", finish)
    report = run(trial, lambda t: [], lambda host, text: text)
    assert report == {"connected": True, "calls": 8, "result": status}


@pytest.mark.parametrize("option", ["--cline-acp", "--kimi-refresh", "--li"])
def test_mismatched_options(monkeypatch, option):
    monkeypatch.setattr(sys, "argv", ["model_trial.py", "codex", "--live", option])
    with pytest.raises(SystemExit) as result:
        main()
    assert result.value.code == 2


def test_acp_one_time_policy(observed):
    from live_cline_acp import permission
    from model_trial import ORDER

    events, _ = observed
    for step, (_, _, name, args) in enumerate(events[1::2]):
        request = {
            "sessionId": "trial",
            "toolCall": {"title": "latch_native__" + name + ": ...", "rawInput": args},
            "options": [
                {"kind": "allow_always", "optionId": "global"},
                {"kind": "allow_once", "optionId": "one"},
            ],
        }
        assert permission(request, "trial", step, ORDER)["outcome"] == {
            "outcome": "selected",
            "optionId": "one",
        }
        for incorrect in (
            {"sessionId": "other"},
            {"options": request["options"][:1]},
            {"toolCall": {"title": "bash: ...", "rawInput": args}},
            {
                "toolCall": {
                    **request["toolCall"],
                    "rawInput": {**args, "extra": "input"},
                }
            },
        ):
            with pytest.raises(ValueError):
                permission({**request, **incorrect}, "trial", step, ORDER)


def test_process_failure_overrides_an_otherwise_valid_turn(
    monkeypatch, trial, observed
):
    events, answer = observed
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess([], 1, stdout=answer.encode()),
    )
    assert run(trial, lambda t: [], lambda h, s: s)["result"] == "client_error"
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess([], 0, stdout=answer.encode()),
    )
    assert run(trial, lambda t: [], lambda h, s: s)["result"] == "passed"
    extra_text = run(trial, lambda t: [], lambda h, s: "Extra\nFINAL: " + s)
    assert extra_text["result"] == "incomplete"
    (trial.logs / "another").write_text("\n".join(map(json.dumps, events)))
    assert run(trial, lambda t: [], lambda h, s: s)["result"] == "incomplete"
