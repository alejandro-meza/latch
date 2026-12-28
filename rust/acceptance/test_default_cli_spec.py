"""Default target selection and daemon administration."""

import re
import socket
import stat

import pytest

from harness import (
    BINARY,
    ROOT,
    SESSION_ID,
    assert_clean_failure,
    eventually,
    running,
)


def test_version_without_a_daemon(default_box):
    manifest = (ROOT / "rust/Cargo.toml").read_text()
    version = re.search(r'^version = "(.+)"', manifest, re.MULTILINE)[1]
    assert default_box.ok("version").strip() == f"latch v{version}"
    assert not (default_box.home / ".latch-rs").exists()
    assert not default_box.processes()


def test_default_target(default_box):
    session = default_box.start("cat")
    assert session in default_box.ok("sessions")
    assert session in default_box.ok("--agent", "default", "sessions")
    # The same private directory as any other agent.
    assert default_box.sock.is_socket()
    for path in (default_box.namespace, default_box.state):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700


@pytest.mark.parametrize("target", ["", "relative.sock", "/nonexistent/latch.sock"])
def test_invalid_socket_never_falls_back(default_box, target):
    session = default_box.start("cat")
    daemon = default_box.daemon_pid()
    text = assert_clean_failure(
        default_box.run("sessions", env={"LATCH_RS_SOCKET": target})
    )
    assert session not in text
    assert default_box.daemon_pid() == daemon
    assert default_box.sessions()[session]["alive"]


@pytest.mark.parametrize("target", ["", "relative.sock", "/nonexistent/latch.sock"])
def test_invalid_socket_never_starts_a_daemon(default_box, target):
    assert_clean_failure(default_box.run("sessions", env={"LATCH_RS_SOCKET": target}))
    assert not default_box.processes()


def test_agent_flag_wins_over_the_variable(default_box):
    session = default_box.start("cat", env={"LATCH_AGENT": "first"})
    variable = {"LATCH_AGENT": "second"}
    assert session not in default_box.sessions(env=variable)
    assert session in default_box.ok("--agent", "first", "sessions", env=variable)


def test_agent_and_socket_conflict(default_box):
    default_box.start("cat")
    target = {"LATCH_RS_SOCKET": str(default_box.sock)}
    # Control: on its own the socket is a valid target.
    default_box.ok("sessions", env=target)
    assert_clean_failure(default_box.run("--agent", "default", "sessions", env=target))
    assert_clean_failure(
        default_box.run("sessions", env={**target, "LATCH_AGENT": "default"})
    )


def test_status_without_a_daemon(default_box):
    assert "not running" in default_box.ok("daemon", "status")
    reply = default_box.json("daemon", "status")
    assert reply["ok"] is True
    assert reply["running"] is False and reply["sessions"] == []
    assert not default_box.processes()


def test_status_with_sessions(default_box):
    sessions = [default_box.start("cat"), default_box.start("cat", "--tmux")]
    text = default_box.ok("daemon", "status")
    assert re.search(r"\bactive\b", text)
    assert all(session in text for session in sessions)
    without_ids = re.sub("|".join(sessions), "", text)
    assert re.search(r"\b2\b", without_ids), text
    reply = default_box.json("daemon", "status")
    assert reply["running"] is True and reply["daemon"]
    assert reply["sessions"] == default_box.json("sessions")["sessions"]


def test_status_on_an_explicit_socket(default_box):
    session = default_box.start("cat")
    target = {"LATCH_RS_SOCKET": str(default_box.sock)}
    assert session in default_box.ok("daemon", "status", env=target)


def test_stop_twice(default_box):
    session = default_box.start("cat")
    daemon = default_box.daemon_pid()
    default_box.ok("daemon", "stop")
    eventually(lambda: not running(daemon), message="the daemon survived")
    assert re.search(r"not running|not active", default_box.ok("daemon", "stop"))
    assert default_box.daemon_pid() is None
    assert session not in default_box.sessions()


def test_stop_only_affects_the_selected_target(default_box):
    kept = default_box.start("cat")
    other = {"LATCH_AGENT": "other"}
    default_box.start("cat", env=other)
    default_box.ok("daemon", "stop", env=other)
    assert default_box.sessions()[kept]["alive"]


@pytest.mark.parametrize("name", ["latch-rs", "latch"])
def test_without_a_subcommand_prints_help(default_box, name):
    link = default_box.home / name
    link.symlink_to(BINARY)
    output = default_box.ok(binary=link)
    assert re.search(rf"^Usage: {re.escape(name)}\s", output, re.MULTILINE), output
    assert "sessions" in output
    assert not default_box.processes()


def test_default_namespace_is_a_plain_agent(default_box):
    """Starting on demand prints the same startup text as a named agent."""
    default = default_box.ok("run", "cat")
    named = default_box.ok("--agent", "named", "run", "cat")
    ids = [SESSION_ID.search(text)[1] for text in (default, named)]
    assert default.replace(ids[0], "ID") == named.replace(ids[1], "ID")


def test_socket_without_a_listener_is_reported(default_box):
    path = default_box.home / "stale.sock"
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
    result = default_box.run("sessions", env={"LATCH_RS_SOCKET": str(path)})
    assert_clean_failure(result)
    assert not default_box.processes()
