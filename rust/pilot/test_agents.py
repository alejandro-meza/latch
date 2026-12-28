"""Process contract and managed namespaces. All children use a private HOME."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import shutil

import pytest

from sandbox import RUST, Sandbox


def invoke(box, *args, status=0, env=None, client=RUST, cwd=None):
    result = box.run(*args, env=env, client=client, cwd=cwd)
    assert result.returncode == status, (result.stdout, result.stderr)
    assert not result.stderr
    assert result.stdout.endswith("\n") and result.stdout.count("\n") == 1
    data = json.loads(result.stdout)
    assert data["v"] == 1 and data["ok"] == (status == 0)
    return data


@contextmanager
def managed(*names):
    with Sandbox(start=False) as box:
        del box.env["LATCH_RS_SOCKET"]
        try:
            yield box
        finally:
            for name in names:
                result = box.run("--agent", name, "stop", client=RUST)
                assert result.returncode == 0, result.stdout
            assert not box.sock.exists()


def test_json_offline_and_invalid_arguments():
    with Sandbox(start=False) as box:
        assert invoke(box, "version", "--json")["version"]
        assert "doctor" in invoke(box, "--json", "--help")["help"]
        assert invoke(box, "--json", "run", status=1)["code"] == "usage"
        assert invoke(box, "--json", "sessions", status=1)["code"] == "transport"
        assert invoke(box, "--json", "stop", status=1)["code"] == "stop"
        assert invoke(box, "--json", "doctor", status=1)["code"] == "unavailable"
        assert (
            invoke(box, "--json", "--agent", "foo", "sessions", status=1)["code"]
            == "target"
        )
        assert not box.sock.exists()
        del box.env["LATCH_RS_SOCKET"]
        for name in ("", "a/b", "..", "ñ", "a" * 33):
            assert (
                invoke(box, "--json", "--agent", name, "sessions", status=1)["code"]
                == "target"
            )
        assert not (box.home / ".latch-rs").exists()


def test_json_captures_and_failures():
    with Sandbox() as box:

        def cli(*args, status=0):
            return invoke(box, "--json", *args, status=status)

        assert cli("run", "cat", "--expect", "[", status=1)["code"] == "invalid_pattern"
        assert cli("sessions")["sessions"] == []
        started = cli("run", "cat", "--expect", "missing", "--timeout", "0")
        sid = started["session_id"]
        assert started["warning"] == "timeout" and not started["found"]
        assert cli("expect", sid, "[", status=1)["code"] == "invalid_pattern"
        body = '[info] hello :rocket: ✨ "quotes"'
        cli("send", sid, body, "--enter")
        data = cli("expect", sid, "missing", "--timeout", "1", status=2)
        assert body in data["output"] and data["code"] == "timeout"
        assert data["session_id"] == sid and not data["found"]
        assert cli("output", sid)["output"] == ""
        cli("send", sid, "next", "--enter")
        assert cli("expect", sid, "next")["found"]
        cli("kill", sid)
        assert cli("send", sid, "x", status=1)["code"] == "not_found"
        ended = cli("run", "printf FINAL", "--expect", "MISSING", status=1)
        assert ended["code"] == "eof" and ended["output"] == "FINAL"
        assert cli("expect", ended["session_id"], "MISSING", status=1)["code"] == "eof"


def test_doctor_cold_and_warm():
    with managed("codex") as box:
        env = {**box.env, "LATCH_AGENT": "codex"}
        before = invoke(box, "--json", "doctor", env=env)
        assert before["ready"] and not before["running"]
        assert before["tmux"] == bool(shutil.which("tmux", path=env["PATH"]))
        assert not (box.home / ".latch-rs").exists()
        started = invoke(
            box,
            "--json",
            "run",
            """sh -c 'echo "<$LATCH_AGENT>$HOME"; cat'""",
            "--expect",
            "<>",
            env=env,
        )
        assert f"<>{box.home}" in started["output"]
        assert invoke(box, "doctor", "--json", "--agent", "codex")["running"]
        socket = Path(before["socket"])
        assert socket.stat().st_mode & 0o777 == 0o600
        assert socket.parent.stat().st_mode & 0o777 == 0o700
        assert invoke(box, "--json", "stop", env=env)["stopped"]
        assert not socket.exists()


def test_doctor_never_runs_python():
    with managed("codex") as box:
        tools = box.home / "tools"
        tools.mkdir()
        python = tools / "python3"
        python.write_text(f"#!/bin/sh\necho called >> '{box.home}/calls'\n")
        python.chmod(0o755)
        env = {
            **box.env,
            "PATH": f"{tools}:{box.env['PATH']}",
            "LATCH_RS_PYTHON": str(python),
        }
        cold = invoke(box, "--json", "--agent", "codex", "doctor", env=env)
        assert cold["python"] is False and cold["ready"]
        # An explicit socket takes a different path through doctor.
        env["LATCH_RS_SOCKET"] = str(box.sock)
        assert invoke(box, "--json", "doctor", env=env, status=1)["code"] == "unavailable"
        assert not (box.home / "calls").exists()


def test_doctor_text():
    with managed("codex") as box:
        result = box.run("--agent", "codex", "doctor")
        assert result.returncode == 0 and not result.stderr
        labels = [line.split(": ")[0] for line in result.stdout.splitlines()]
        assert labels == ["Socket", "Running", "Daemon", "tmux", "Ready"]
        assert "python" not in result.stdout.lower()


@pytest.mark.parametrize("backend", [(), ("--tmux",)])
def test_concurrent_agents(backend):
    names = ("codex", "kimi")
    with managed(*names) as box:

        def cli(name, *args, status=0):
            return invoke(box, "--json", "--agent", name, *args, status=status)

        def create(name):
            return cli(name, "run", *backend, "cat")["session_id"]

        with ThreadPoolExecutor(max_workers=6) as pool:
            ids = list(pool.map(create, names * 3))
        a, b = ids[:2]
        for i, name in enumerate(names):
            assert {row["id"] for row in cli(name, "sessions")["sessions"]} == set(
                ids[i::2]
            )
        for command in (
            ("send", b, "oops"),
            ("output", b),
            ("expect", b, "X"),
            ("kill", b),
        ):
            assert cli("codex", *command, status=1)["code"] == "not_found"
        cli("codex", "send", a, "ONLY_A", "--enter")
        cli("kimi", "send", b, "ONLY_B", "--enter")
        assert (
            "ONLY_B"
            not in cli("codex", "expect", a, "ONLY_A", "--timeout", "3")["output"]
        )
        cli("codex", "stop")
        assert (
            "ONLY_A"
            not in cli("kimi", "expect", b, "ONLY_B", "--timeout", "3")["output"]
        )
        assert cli("kimi", "kill", b)["session_id"] == b
