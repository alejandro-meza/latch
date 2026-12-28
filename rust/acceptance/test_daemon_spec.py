"""Daemon startup, requests, logging, and session recovery."""

import os
import re
import signal
import socket
import stat
import threading

import pytest

from harness import assert_clean_failure, eventually, running


def logs(box):
    return {path.name: path.read_text() for path in box.state.glob("daemon.log*")}


def test_first_request_starts_the_daemon(box):
    assert box.daemon_pid() is None
    session = box.json("run", "cat")["session_id"]
    assert re.fullmatch(r"[0-9A-Za-z]{8}", session)
    assert running(box.daemon_pid())


def test_send_and_read_in_separate_requests(box, backend):
    session = box.start("cat", *backend)
    box.ok("send", session, "hello daemon", "--enter")
    assert "hello daemon" in box.read_until(session, "hello daemon")


def test_listing_and_state(box, backend):
    session = box.start("cat", *backend)
    item = box.sessions()[session]
    assert item["alive"] is True and item["command"] == "cat"


def test_kill_leaves_the_listing(box):
    kept, removed = box.start("cat"), box.start("cat")
    box.ok("kill", removed)
    assert set(box.sessions()) == {kept}


def test_two_sessions_are_independent(box, backend):
    first, second = box.start("cat", *backend), box.start("cat", *backend)
    box.ok("send", first, "message_a", "--enter")
    box.ok("send", second, "message_b", "--enter")
    assert "message_b" not in box.read_until(first, "message_a")
    assert "message_a" not in box.read_until(second, "message_b")


def test_remote_wait_matches(box, backend):
    session = box.start("sh -c 'sleep 1; echo DAEMON_READY; sleep 30'", *backend)
    reply = box.json("expect", session, "DAEMON_READY", "--timeout", "10")
    assert reply["found"] is True and "DAEMON_READY" in reply["output"]


def test_remote_wait_timeout_keeps_the_session(box, backend):
    session = box.start(box.gate("echo PRELUDE"), *backend)
    box.settle(session)
    box.open_gate()
    reply = box.json("expect", session, "NEVER_APPEARS", "--timeout", "1", code=2)
    assert reply["found"] is False and "PRELUDE" in reply["output"]
    assert box.sessions()[session]["alive"]


def test_daemon_strips_ansi_on_request(box):
    command = box.gate(
        r"printf '\033[31mHELLO\033[0m\n'", r"printf '\033[31mAGAIN\033[0m\n'"
    )
    session = box.start(command)
    box.settle(session)
    box.open_gate(0)
    # Ask the daemon itself, so that a client-side filter cannot hide a gap.
    seen = []

    def probe(strip, text):
        reply = box.rpc("output", session_id=session, strip_ansi=strip)
        seen.append(reply["output"])
        return text in "".join(seen)

    eventually(lambda: probe(True, "HELLO"))
    assert "\x1b" not in "".join(seen)
    seen.clear()
    box.open_gate(1)
    eventually(lambda: probe(False, "AGAIN"))
    assert "\x1b" in "".join(seen)


def test_unknown_session_is_an_error(box):
    box.start("cat")
    assert "not found" in assert_clean_failure(box.run("output", "00000000"))
    assert box.json("output", "00000000", code=1)["code"] == "not_found"
    assert box.rpc("output", session_id="00000000")["code"] == "not_found"


@pytest.mark.parametrize("answer", [b"", b"not json"])
def test_broken_reply_points_to_the_log(box, answer):
    path = box.home / "broken.sock"
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        server.listen()
        server.settimeout(10)

        def serve():
            connection, _ = server.accept()
            with connection:
                while connection.recv(4096):
                    pass
                connection.sendall(answer)

        thread = threading.Thread(target=serve)
        thread.start()
        try:
            result = box.run(
                "sessions", env={"LATCH_AGENT": None, "LATCH_RS_SOCKET": str(path)}
            )
        finally:
            thread.join(timeout=15)
    assert "daemon.log" in assert_clean_failure(result)


def test_refused_connection_points_to_the_log(box):
    path = box.home / "refused.sock"
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
    result = box.run(
        "sessions", env={"LATCH_AGENT": None, "LATCH_RS_SOCKET": str(path)}
    )
    assert "daemon.log" in assert_clean_failure(result)


def test_session_starts_in_the_callers_directory(box, backend):
    elsewhere = box.home / "elsewhere"
    elsewhere.mkdir()
    box.ok("run", "cat")
    reply = box.json(
        "run", *backend, "sh -c 'pwd; sleep 1'", "--expect", "elsewhere", cwd=elsewhere
    )
    assert str(elsewhere) in reply["output"]


def test_new_accepts_a_cwd_and_the_daemon_ignores_the_launchers(box):
    elsewhere = box.home / "elsewhere"
    elsewhere.mkdir()
    box.ok("run", "cat", cwd=elsewhere)
    # The namespace is the home of a managed daemon. See the README.
    assert os.readlink(f"/proc/{box.daemon_pid()}/cwd") == str(box.namespace)
    session = box.rpc("new", command="sh -c 'pwd; sleep 5'", cwd=str(elsewhere))
    assert str(elsewhere) in box.read_until(session["session_id"], "elsewhere")


def test_missing_directory_is_an_error(box, backend):
    box.start("cat")
    assert_clean_failure(box.run("run", *backend, "cat", "--cwd", "/does/not/exist"))
    reply = box.rpc(
        "new",
        command="cat",
        cwd="/does/not/exist",
        backend="tmux" if backend else "pty",
    )
    assert reply.get("error") and "session_id" not in reply
    assert len(box.sessions()) == 1


def test_log_records_start_and_stop(box):
    box.start("cat")
    daemon = box.daemon_pid()
    log = box.state / "daemon.log"
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    stopping = box.popen("stop")
    _, stderr = stopping.communicate(timeout=15)
    assert stopping.returncode == 0, stderr
    eventually(lambda: not running(daemon))
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    lines = log.read_text().splitlines()
    assert any(
        re.search(r"\bstarted\b", line) and str(daemon) in line for line in lines
    )
    # The line names whoever asked for the stop, not the daemon.
    assert any(
        re.search(rf"\bstop\b.*\bpid={stopping.pid}\b", line) for line in lines
    ), lines


def test_log_records_a_signal(box):
    box.start("cat")
    box.kill_daemon(signal.SIGTERM)
    text = (box.state / "daemon.log").read_text()
    assert re.search(r"signal\D*15\b|SIGTERM", text), text


def test_previous_log_is_kept(box):
    box.start("cat")
    first = box.kill_daemon()
    before = (box.state / "daemon.log").read_text()
    assert str(first) in before
    box.sessions()
    assert before in (box.state / "daemon.log.1").read_text()
    assert str(box.daemon_pid()) in (box.state / "daemon.log").read_text()


def test_sent_text_is_not_logged(box, backend):
    secret, variable = "TEST_SECRET_TEXT", "TEST_SECRET_VARIABLE"
    session = box.start("cat", *backend, env={"PRIVATE": variable})
    box.ok("send", session, secret, "--enter")
    box.ok("expect", session, secret, "--timeout", "5")
    # A failing request is the likeliest place for a dump of its fields.
    box.run("send", "00000000", secret)
    box.ok("stop")
    box.sessions()
    recorded = logs(box)
    assert set(recorded) >= {"daemon.log", "daemon.log.1"}
    for text in recorded.values():
        assert secret not in text and variable not in text


def test_tmux_session_survives_a_daemon_crash(box):
    session = box.start("sh -c 'sleep 300'", "--tmux")
    box.kill_daemon()
    item = box.sessions()[session]
    assert item["alive"] is True and item["adopted"] is True
    assert item["command"] == "sh -c 'sleep 300'"
    names = ("list-sessions", "-F", "#{session_name}")
    assert f"latch-{session}" in box.tmux(*names, dedicated=True).splitlines()
    box.ok("kill", session)
    assert session not in box.sessions()
    left = box.tmux(*names, dedicated=True, check=False).splitlines()
    assert f"latch-{session}" not in left


def test_lost_pty_session_reports_the_restart(box):
    session = box.start("cat")
    box.kill_daemon()
    text = assert_clean_failure(box.run("output", session))
    assert re.search(r"restart|reinici", text, re.IGNORECASE), text


def test_session_uses_the_clients_environment(box, backend):
    box.ok("run", *backend, "cat", env={"FOO": "a", "DAEMON_ONLY": "1"})
    output = box.ok(
        "run",
        *backend,
        "sh -c 'echo FOO=$FOO SD=[$DAEMON_ONLY]; sleep 1'",
        "--expect",
        r"SD=\[",
        env={"FOO": "b"},
    )
    assert "FOO=b SD=[]" in output


def test_new_without_env_uses_the_daemons(box, backend):
    box.ok("run", "cat", env={"DAEMON_ONLY": "1"})
    session = box.rpc(
        "new",
        command="sh -c 'echo SD=[$DAEMON_ONLY]; sleep 5'",
        backend="tmux" if backend else "pty",
    )["session_id"]
    assert "SD=[1]" in box.read_until(session, "SD=[")


@pytest.mark.parametrize(("daemon_mask", "caller_mask"), [(0o022, 0o077), (0o077, 0o022)])
def test_session_uses_the_callers_umask(box, backend, daemon_mask, caller_mask):
    box.ok("run", *backend, "cat", umask=daemon_mask)
    box.ok(
        "run",
        *backend,
        "sh -c 'touch created && echo READY; exec cat'",
        "--expect",
        "READY",
        umask=caller_mask,
    )
    assert stat.S_IMODE((box.home / "created").stat().st_mode) == 0o666 & ~caller_mask
