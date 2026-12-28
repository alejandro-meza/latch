"""Default namespace, daemon administration and bare invocation."""

import json
import re
import socket
import threading

import pytest

from sandbox import RUST, Sandbox
from test_agents import invoke, managed


def start_cat(box, *args, env=None):
    result = box.run(*args, "run", "cat", env=env)
    assert result.returncode == 0, (result.stdout, result.stderr)
    return re.search(r"Session ID: (\w+)", result.stdout)[1]


def session_ids(box, *args, env=None):
    listing = invoke(box, "--json", *args, "sessions", env=env)["sessions"]
    return [session["id"] for session in listing]


def test_default_target():
    with managed("default") as box:
        sid = start_cat(box)
        assert sid in box.run("sessions").stdout
        assert session_ids(box, "--agent", "default") == [sid]
        root = box.home / ".latch-rs"
        assert [path.name for path in root.iterdir()] == ["default"]
        for path in (root, root / "default", root / "default/.latch"):
            assert path.stat().st_mode & 0o777 == 0o700


def test_target_precedence():
    with managed("default", "from-env", "from-flag") as box:
        env = {**box.env, "LATCH_AGENT": "from-env"}
        default = start_cat(box)
        from_env = start_cat(box, env=env)
        from_flag = start_cat(box, "--agent", "from-flag", env=env)
        assert session_ids(box) == [default]
        assert session_ids(box, env=env) == [from_env]
        assert session_ids(box, "--agent", "from-flag", env=env) == [from_flag]

        both = {**env, "LATCH_RS_SOCKET": str(box.sock)}
        assert invoke(box, "--json", "sessions", env=both, status=1)["code"] == "target"


def test_status_and_stop_without_daemon():
    with managed() as box:
        result = box.run("daemon", "status")
        assert result.returncode == 0 and "not running" in result.stdout
        assert invoke(box, "--json", "daemon", "status") == {
            "v": 1,
            "ok": True,
            "running": False,
            "daemon": None,
            "sessions": [],
        }
        result = box.run("daemon", "stop")
        assert result.returncode == 0 and "was not running" in result.stdout
        assert not (box.home / ".latch-rs").exists()


def test_status_and_repeated_stop():
    with managed("default") as box:
        sid = start_cat(box)
        text = box.run("daemon", "status")
        assert text.returncode == 0
        assert "active — 1 session(s) (1 alive)" in text.stdout
        assert f"{sid}  cat  alive" in text.stdout
        status = invoke(box, "daemon", "status", "--json")
        assert status["running"] is True and status["daemon"] == "rust"
        assert status["sessions"] == invoke(box, "--json", "sessions")["sessions"]

        first, second = [box.run("daemon", "stop") for _ in range(2)]
        assert first.returncode == second.returncode == 0
        assert "Daemon stopped." in first.stdout
        assert "was not running" in second.stdout
        assert not (box.home / ".latch-rs/default/.latch/latch.sock").exists()
        assert "not running" in box.run("daemon", "status").stdout

        # Both spellings keep the JSON of the existing `stop`.
        stopped = {"v": 1, "ok": True, "stopped": True}
        assert invoke(box, "--json", "daemon", "stop") == stopped
        assert invoke(box, "--json", "stop") == stopped


def test_status_on_explicit_socket():
    with Sandbox() as box:

        def status_text():
            result = box.run("daemon", "status")
            assert result.returncode == 0
            return result.stdout

        assert "0 session(s)" in status_text()
        sid = start_cat(box)
        assert sid in status_text()
        assert invoke(box, "--json", "daemon", "status")["daemon"] == "rust"
        assert invoke(box, "--json", "daemon", "stop", status=1)["code"] == "stop"
        assert box.daemon.poll() is None

        box.daemon.terminate()
        box.daemon.wait(timeout=3)
        assert "not running" in status_text()

        plain = box.home / "plain"
        plain.touch()
        for path, code in (("", "target"), ("a.sock", "target"), (plain, "transport")):
            env = {**box.env, "LATCH_RS_SOCKET": str(path)}
            failure = invoke(box, "--json", "daemon", "status", env=env, status=1)
            assert failure["code"] == code


@pytest.mark.parametrize("answered", [0, 1])
def test_status_does_not_restart_a_vanishing_daemon(answered):
    """The listener exits before the ping reply or right after it."""
    with managed() as box:
        directory = box.home / ".latch-rs/default/.latch"
        for path in (directory.parents[1], directory.parent, directory):
            path.mkdir(mode=0o700)
        path = directory / "latch.sock"
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(path))
            listener.listen()
            listener.settimeout(8)

            def serve():
                client, _ = listener.accept()
                with client:
                    with client.makefile("rb") as request:
                        assert json.load(request)["action"] == "ping"
                    path.unlink()
                    listener.close()
                    if answered:
                        client.sendall(b'{"pong":true,"daemon":"rust"}')

            server = threading.Thread(target=serve)
            server.start()
            status = invoke(box, "--json", "daemon", "status")
            server.join()
        assert status["running"] is False and status["sessions"] == []
        assert list(directory.iterdir()) == []


@pytest.mark.parametrize("name", ["latch", "latch-rs"])
def test_help_without_subcommand(name):
    with managed() as box:
        client = box.home / name
        client.symlink_to(RUST)
        result = box.run(client=client)
        assert result.returncode == 0 and not result.stderr
        assert f"Usage: {name} [OPTIONS] <COMMAND>" in result.stdout
        assert result.stdout == box.run("--help", client=client).stdout
        assert invoke(box, "--json", client=client)["help"] == result.stdout
        assert box.run("--agent", "a", client=client).stdout == result.stdout
        assert box.run("daemon", client=client).returncode == 2
        assert not (box.home / ".latch-rs").exists()
