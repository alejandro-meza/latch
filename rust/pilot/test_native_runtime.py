"""Check the managed daemon as a standalone executable under a private HOME."""

import json
from pathlib import Path
import shutil
import socket
import time

import pytest

from sandbox import RUST, Sandbox
from test_agents import invoke, managed


@pytest.mark.parametrize("backend", [(), ("--tmux",)])
def test_copied_binary_without_python(backend):
    with managed("solo") as box:
        # Copy just the release executable. Neither the client nor the server
        # has a Python interpreter, package or venv on its executable path.
        tools = box.home / "bin"
        tools.mkdir()
        client = shutil.copy2(RUST, tools / "latch-rs")
        allowed = ["cat"]
        if backend:
            allowed += ["tmux", "sh", "sleep"]
        for command in allowed:
            (tools / command).symlink_to(shutil.which(command, path="/usr/bin:/bin"))
        box.env["PATH"] = str(tools)

        def cli(*args, status=0):
            return invoke(
                box, "--json", "--agent", "solo", *args, client=client, status=status
            )

        cold = cli("doctor")
        assert cold["ready"] and not cold["running"] and not cold["python"]
        assert cold["tmux"] == bool(backend)
        assert cold["daemon"] == "rust"
        assert not Path(cold["socket"]).parent.exists()
        sid = cli("run", *backend, "cat")["session_id"]
        warm = cli("doctor")
        assert warm["running"] and warm["daemon"] == "rust"
        pid = int(Path(warm["socket"]).with_name("latch.pid").read_text())
        assert Path(f"/proc/{pid}/exe").samefile(client)
        assert cli("sessions")["sessions"][0]["id"] == sid
        cli("send", sid, "solo ✓", "--enter")
        found = cli("expect", sid, "solo ✓", "--timeout", "3")
        assert found["found"] and "solo ✓" in found["output"]
        assert cli("output", sid)["output"] == ""
        cli("kill", sid)
        if not backend:
            assert cli("run", "--tmux", "cat", status=1)["code"] == "daemon"
        cli("stop")
        assert not Path(warm["socket"]).exists()


def test_private_logs_rotate_and_hide_data():
    with managed("logs") as box:
        box.env.update(LATCH_AGENT="logs", PRIVATE_MARKER="SYNTHETIC_ENV_MARKER")

        def cli(*args, status=0):
            return invoke(box, "--json", *args, status=status)

        directory = Path(cli("doctor")["socket"]).parent
        sid = cli("run", "cat")["session_id"]
        cli("send", sid, "SYNTHETIC_INPUT_MARKER", "--enter")
        cli("run", "SYNTHETIC_CMD_MARKER", status=1)
        log = directory / "daemon.log"
        assert all(
            (directory / file).stat().st_mode & 0o777 == 0o600
            for file in ("daemon.log", "latch.sock", "latch.pid")
        )
        cli("stop")
        assert not (directory / "latch.pid").exists()
        first = log.read_text()
        assert "Rust daemon started" in first and "stop requested by pid=" in first
        assert "SYNTHETIC_" not in first
        assert cli("sessions")["sessions"] == []
        assert log.with_suffix(".log.1").read_text() == first
        assert "stop requested" not in log.read_text()


def test_unattended_exit_is_reaped_and_final_text_retained():
    with Sandbox() as box:
        result = invoke(
            box, "--json", "run", "sh -c 'echo $$ > child.pid; sleep 0.4; printf DONE'"
        )
        pid = int((box.home / "child.pid").read_text())
        until = time.monotonic() + 4
        while Path(f"/proc/{pid}").exists():
            assert time.monotonic() < until
            time.sleep(0.04)
        assert invoke(box, "--json", "output", result["session_id"])["output"] == "DONE"


def test_rpc_validates_requests_and_serves_other_connections():
    with Sandbox() as box:

        def rpc(body):
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(3)
                client.connect(str(box.sock))
                client.sendall(body)
                client.shutdown(socket.SHUT_WR)
                return json.load(client.makefile("rb"))

        with socket.socket(socket.AF_UNIX) as slow:
            slow.connect(str(box.sock))
            slow.sendall(b'{"action":')
            for bad in (
                b"{",
                b'{"action":"new","command":"cat","env":{"A":3}}',
                b'{"action":"bogus"}',
            ):
                assert "error" in rpc(bad)
            assert rpc(b'{"action":"ping"}') == {"pong": True}
            assert rpc(b'{"action":"list"}') == {"sessions": []}
            assert (
                rpc(b'{"action":"alive","session_id":"00000000"}')["code"]
                == "not_found"
            )


def test_signal_then_managed_restart_adopts_panes():
    with managed("restart") as box:
        box.env["LATCH_AGENT"] = "restart"

        def cli(*args, status=0):
            return invoke(box, "--json", *args, status=status)

        old = cli("run", "cat")["session_id"]
        pane = cli("run", "--tmux", "cat")["session_id"]
        dead = cli("run", "--tmux", "true")["session_id"]
        directory = Path(cli("doctor")["socket"]).parent
        import os
        import signal

        pid = int((directory / "latch.pid").read_text())
        assert Path(f"/proc/{pid}/exe").samefile(RUST)
        assert Path(f"/proc/{pid}/cwd").samefile(directory.parent)
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 4
        while (directory / "latch.pid").exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        rows = {s["id"]: s for s in cli("sessions")["sessions"]}
        assert set(rows) == {pane, dead}
        assert all(entry["adopted"] for entry in rows.values())
        assert rows[pane]["alive"] and not rows[dead]["alive"]
        assert cli("output", old, status=1)["code"] == "not_found"
        cli("send", pane, "RESTARTED", "--enter")
        assert cli("expect", pane, "RESTARTED", "--timeout", "3")["found"]
        assert "signal=15" in (directory / "daemon.log.1").read_text()


def test_regex_and_split_utf8_read():
    with Sandbox() as box:
        result = invoke(
            box,
            "--json",
            "run",
            r"""sh -c 'printf "\303"; sleep 0.05; printf "\261 alpha alpha"; sleep 0.1'""",
            "--expect",
            r"ñ (?=alpha)(\w+) \1",
            "--timeout",
            "3",
        )
        assert result["found"] and result["output"] == "ñ alpha alpha"
