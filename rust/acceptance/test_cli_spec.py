"""Command-line behavior for running and controlling sessions."""

import fcntl
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time

import pytest

from harness import BINARY, SESSION_ID, assert_clean_failure, eventually

READ_LINE = """\
import sys
print("READY", flush=True)
line = sys.stdin.readline().rstrip("\\n")
print("GOT", repr(line), flush=True)
sys.stdin.read()
"""

READ_BYTES = """\
import os, sys, tty
tty.setraw(0)
os.write(1, b"READY\\r\\n")
data = b""
while len(data) < int(sys.argv[1]):
    data += os.read(0, 64)
os.write(1, b"GOT " + data.hex().encode() + b"\\r\\n")
os.read(0, 1)
"""


def line_reader(box, flags=()):
    path = box.script("read_line.py", READ_LINE)
    return box.start(f"{sys.executable} {path}", *flags, "--expect", "READY")


def test_run_prints_a_session_id(box):
    result = box.run("run", "cat")
    assert result.returncode == 0
    assert SESSION_ID.search(result.stdout)


def test_run_expect_finds_the_pattern(box):
    command = "bash -c 'sleep 0.2 && echo CLI_READY'"
    output = box.ok("run", command, "--expect", "CLI_READY", "--timeout", "5")
    assert "Pattern found" in output


def test_run_expect_timeout_warns_and_keeps_the_session(box):
    output = box.ok("run", "cat", "--expect", "NEVER", "--timeout", "1")
    assert "Timeout" in output and "still active" in output
    session = SESSION_ID.search(output)[1]
    assert session in box.ok("sessions")
    assert box.sessions()[session]["alive"]


def test_run_tmux_is_listed_with_its_backend(box):
    command = "bash -c 'echo TMUX_HELLO; sleep 5'"
    output = box.ok(
        "run", "--tmux", command, "--expect", "TMUX_HELLO", "--timeout", "5"
    )
    assert "Pattern found" in output
    session = SESSION_ID.search(output)[1]
    assert re.search(rf"{session}.*\(tmux\)", box.ok("sessions"))


@pytest.mark.parametrize("args", [("sessions",), ("daemon", "status")])
def test_session_list_escapes_control_characters(box, args):
    command = "cat # \x1b\t\x7f\u009b\n"
    session = box.start(command)
    text = box.ok(*args)
    assert r"cat # \u{1b}\t\u{7f}\u{9b}\n" in text
    assert box.sessions()[session]["command"] == command
    assert box.json(*args)["sessions"][0]["command"] == command


def test_cli_error_escapes_control_characters(box):
    socket_name = "/" + "x" * 108 + "\x1b\x7f\u009b"
    env = {"LATCH_AGENT": None, "LATCH_RS_SOCKET": socket_name}
    text = assert_clean_failure(box.run("sessions", env=env))
    assert r"\u{1b}\u{7f}\u{9b}" in text
    assert socket_name not in text
    assert socket_name in box.json("sessions", code=1, env=env)["message"]


def test_send_reaches_a_later_expect(box, backend):
    session = box.start("cat", *backend)
    box.ok("send", session, "cross process", "--enter")
    assert "Pattern found" in box.ok(
        "expect", session, "cross process", "--timeout", "5"
    )


def test_fast_reply_is_not_lost(box):
    session = box.start(f"{sys.executable} -i -q", "--expect", ">>>")
    box.ok("send", session, "print('fast', 2)", "--enter")
    # Give the reply time to arrive before anyone reads it.
    time.sleep(0.5)
    box.ok("expect", session, "fast 2", "--timeout", "3")


def test_output_strips_ansi_on_request(box):
    command = box.gate(
        r"printf '\033[32mGREEN\033[0m\n'", r"printf '\033[32mBLUE\033[0m\n'"
    )
    session = box.start(command)
    box.open_gate(0)
    clean = ""
    until = time.monotonic() + 5
    while "GREEN" not in clean and time.monotonic() < until:
        clean += box.ok("output", session, "--strip-ansi")
    assert "GREEN" in clean and "\x1b" not in clean
    # Control: the program does emit escapes when nobody strips them.
    box.open_gate(1)
    assert "\x1b[32mBLUE" in box.read_until(session, "BLUE")


def test_expect_blocks_until_the_pattern(box, backend):
    session = box.start("sh -c 'sleep 3; echo FOUND; sleep 30'", *backend)
    started = time.monotonic()
    output = box.ok("expect", session, "FOUND", "--timeout", "10")
    assert "Pattern found" in output
    assert 1 < time.monotonic() - started < 8


def test_expect_timeout_returns_2_and_keeps_the_session(box, backend):
    session = box.start("cat", *backend)
    result = box.run("expect", session, "NEVER_APPEARS", "--timeout", "1")
    assert "Timeout" in assert_clean_failure(result, code=2)
    assert box.sessions()[session]["alive"]


def test_expect_timeout_shows_the_capture(box, backend):
    session = box.start("sh -c 'sleep 1; echo BEFORE_TIMEOUT; sleep 30'", *backend)
    result = box.run("expect", session, "NEVER_APPEARS", "--timeout", "3")
    assert result.returncode == 2
    _, heading, captured = result.stdout.partition("Captured before timeout:")
    assert heading and "BEFORE_TIMEOUT" in captured


def test_sessions_lists_a_new_session(box):
    session = box.start("cat")
    assert session in box.ok("sessions")


def test_kill_removes_the_session(box, backend):
    session = box.start("cat", *backend)
    box.ok("kill", session)
    assert session not in box.ok("sessions")


def test_daemon_status_reports_active(box):
    box.start("cat")
    assert re.search(r"\bactive\b", box.ok("daemon", "status"))


def test_kill_of_an_unknown_id_returns_1(box):
    assert_clean_failure(box.run("kill", "00000000"))


def test_daemon_crash_during_expect(box):
    session = box.start("sh -c 'sleep 300'", "--tmux")
    waiting = box.popen("expect", session, "NEVER", "--timeout", "60")
    time.sleep(1)
    assert waiting.poll() is None
    box.kill_daemon()
    stdout, stderr = waiting.communicate(timeout=10)
    assert waiting.returncode == 1
    lines = [line for line in (stdout + stderr).splitlines() if line.strip()]
    assert len(lines) == 1, lines
    assert "Traceback" not in lines[0] and "panicked" not in lines[0]
    assert re.search(rf"{session}.*adopted", box.ok("sessions"))


def test_send_decodes_typed_escapes(box, backend):
    session = line_reader(box, backend)
    box.ok("send", session, r"a\tb\r")
    # The screen shows Python's repr, where a tab is spelled backslash and t.
    box.ok("expect", session, re.escape(r"GOT 'a\tb'"), "--timeout", "5")


def test_send_raw_keeps_the_text(box, backend):
    session = line_reader(box, backend)
    box.ok("send", session, r"a\tb", "--raw", "--enter")
    box.ok("expect", session, re.escape(r"GOT 'a\\tb'"), "--timeout", "5")


def test_send_keeps_an_unknown_backslash(box, backend):
    session = line_reader(box, backend)
    box.ok("send", session, r"C:\dir\x4", "--enter")
    box.ok("expect", session, re.escape(r"GOT 'C:\\dir\\x4'"), "--timeout", "5")


def test_send_decodes_an_escaped_backslash(box, backend):
    session = line_reader(box, backend)
    box.ok("send", session, r"\\r", "--enter")
    box.ok("expect", session, re.escape(r"GOT '\\r'"), "--timeout", "5")


def test_send_decodes_every_documented_escape(box, backend):
    path = box.script("read_bytes.py", READ_BYTES)
    session = box.start(f"{sys.executable} {path} 7", *backend, "--expect", "READY")
    box.ok("send", session, r"\t\b\x41\e\\\n\r")
    # The tmux backend types \b and \n as the Backspace and Enter keys.
    received = "097f411b5c0d0d" if backend else "0908411b5c0a0d"
    box.ok("expect", session, f"GOT {received}", "--timeout", "5")


def test_run_uses_the_callers_directory(box, backend):
    first, second = box.home / "first", box.home / "second"
    first.mkdir()
    second.mkdir()
    box.ok("run", "cat", cwd=first)
    box.ok(
        "run", *backend, "sh -c 'pwd; sleep 2'", "--expect", f"{second}\\s", cwd=second
    )


@pytest.mark.parametrize("relative", [False, True])
def test_run_cwd_option(box, backend, relative):
    target = box.home / "target"
    target.mkdir()
    option = "target" if relative else target
    output = box.ok(
        "run",
        *backend,
        "sh -c 'pwd; sleep 2'",
        "--cwd",
        option,
        "--expect",
        "target\\s",
    )
    assert str(target) in output


def test_run_rejects_a_missing_cwd(box, backend):
    assert_clean_failure(box.run("run", *backend, "cat", "--cwd", "/does/not/exist"))
    assert not box.sessions()


def test_run_uses_the_callers_environment(box, backend):
    box.ok("run", *backend, "cat", env={"FOO": "a"})
    output = box.ok(
        "run",
        *backend,
        "sh -c 'echo FOO=$FOO; sleep 1'",
        "--expect",
        r"FOO=\w",
        env={"FOO": "b"},
    )
    assert "FOO=b" in output


def test_daemon_secret_does_not_leak(box, backend):
    secret = {"CLAUDE_CODE_MESSAGING_TOKEN": "x"}
    box.ok("run", *backend, "cat", env=secret)
    command = "sh -c 'echo T=[$CLAUDE_CODE_MESSAGING_TOKEN]; sleep 1'"
    output = box.ok("run", *backend, command, "--expect", r"T=\[")
    assert "T=[]" in output


def test_terminal_variables_of_the_caller_do_not_propagate(box, backend):
    caller = {
        "TMUX": "/caller/socket,1,0",
        "TMUX_PANE": "%987",
        "COLUMNS": "4321",
        "LINES": "1234",
    }
    path = box.script(
        "terminal.sh", "echo V=[$TMUX][$TMUX_PANE][$COLUMNS][$LINES]END\nsleep 5\n"
    )
    command = f"sh {shlex.quote(str(path))}"
    output = box.ok("run", *backend, command, "--expect", "END", env=caller)
    if not backend:
        assert "V=[][][][]END" in output
    for value in caller.values():
        assert value not in output


def test_killed_session_ends_its_program(box, backend):
    path = box.script("pid.sh", "echo $$ > pid\nexec sleep 300\n")
    session = box.start(f"sh {path}", *backend)
    pid_file = box.home / "pid"
    pid = int(eventually(lambda: pid_file.exists() and pid_file.read_text().strip()))
    assert pid in box.processes()
    box.ok("kill", session)
    eventually(lambda: pid not in box.processes(), message="the program survived")


def test_screen_shows_text_that_was_already_read(box):
    command = "sh -c 'echo STATUS ok; sleep 300'"
    session = box.start(command, "--tmux", "--expect", "STATUS ok")
    box.settle(session)
    for _ in range(2):
        assert "STATUS ok" in box.ok("output", session, "--screen")


def test_screen_keeps_pending_output(box):
    session = box.start(box.gate("echo PENDING"), "--tmux")
    box.settle(session)
    box.open_gate()
    eventually(lambda: "PENDING" in box.read(session, "--screen"))
    assert "PENDING" in box.read(session)


def test_screen_shows_only_the_visible_part(box):
    session = box.start(box.gate("seq -f 'line-%g.' 200"), "--tmux")
    box.open_gate()
    box.ok("expect", session, r"line-200\.", "--timeout", "5")
    screen = box.read(session, "--screen")
    assert "line-200." in screen and "line-1." not in screen


def test_screen_answers_during_a_wait(box):
    command = "sh -c 'echo STATUS ok; sleep 300'"
    session = box.start(command, "--tmux", "--expect", "STATUS ok")
    waiting = box.popen("expect", session, "NEVER", "--timeout", "20")
    try:
        time.sleep(1)
        started = time.monotonic()
        assert "STATUS ok" in box.read(session, "--screen")
        assert time.monotonic() - started < 5
        assert waiting.poll() is None
    finally:
        waiting.kill()
        waiting.communicate()


def test_screen_of_a_finished_program(box):
    session = box.start("echo FINAL", "--tmux")
    eventually(lambda: not box.sessions()[session]["alive"])
    assert "FINAL" in box.read(session, "--screen")


def test_screen_needs_a_tmux_session(box):
    session = box.start(box.gate("echo PENDING"))
    box.open_gate()
    reply = box.json("output", session, "--screen", code=1)
    assert reply["code"] == "unsupported" and "--tmux" in reply["message"]
    assert box.rpc("screen", session_id=session)["code"] == "unsupported"
    assert "PENDING" in box.read_until(session, "PENDING")


def ask_daemon(box, call, response=None):
    """Run call(env) against a daemon that returns one reply."""
    if response is None:
        response = {"error": "Invalid RPC request"}
    path = box.home / "old.sock"
    requests = []

    def serve(listener):
        client, _ = listener.accept()
        with client, client.makefile("rb") as reader:
            requests.append(json.load(reader))
            client.sendall(json.dumps(response).encode())

    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(10)
        listener.bind(str(path))
        listener.listen()
        server = threading.Thread(target=serve, args=(listener,))
        server.start()
        env = {"LATCH_AGENT": None, "LATCH_RS_SOCKET": str(path)}
        result = call(env)
        server.join()
    return requests, result


@pytest.mark.parametrize("flags", [(), ("--strip-ansi",)])
def test_screen_strips_c1_controls_on_request(box, flags):
    raw = "BE\u009b31mFO\u0085RE"
    requests, reply = ask_daemon(
        box,
        lambda env: box.json("output", "ab123456", "--screen", *flags, env=env),
        {"output": raw},
    )
    assert requests == [{"action": "screen", "session_id": "ab123456"}]
    assert reply["output"] == ("BEFORE" if flags else raw)


def test_screen_explains_a_daemon_that_predates_it(box):
    requests, reply = ask_daemon(
        box,
        lambda env: box.json("output", "ab123456", "--screen", code=1, env=env),
    )
    assert requests == [{"action": "screen", "session_id": "ab123456"}]
    assert reply["code"] == "daemon" and "latch daemon stop" in reply["message"]


def attach_fails(box, *args, env=None):
    with box.terminal("attach", *args, env=env) as person:
        assert person.wait() == 1
        return person.read()


def test_attach_shows_the_session_and_types_into_it(box):
    session = line_reader(box, ["--tmux"])
    with box.terminal("attach", session) as person:
        person.see("READY")
        person.see(session)
        person.type(b"hello\r")
        person.see("GOT 'hello'")


def test_leaving_keeps_the_session(box):
    session = line_reader(box, ["--tmux"])
    with box.terminal("attach", session) as person:
        person.see("READY")
        assert person.leave() == 0
    assert box.sessions()[session]["alive"] is True


def test_tmux_shortcuts_reach_the_program(box):
    path = box.script("read_bytes.py", READ_BYTES)
    command = f"{sys.executable} {path} 5"
    session = box.start(command, "--tmux", "--expect", "READY")
    with box.terminal("attach", session) as person:
        person.see("READY")
        person.type(b"\x02c\x02d\x03")
        person.see("GOT 0263026403")
        assert person.process.poll() is None
    windows = box.tmux("list-windows", "-a", "-F", "#{session_name}", dedicated=True)
    assert sorted(windows.splitlines()) == ["_holder", f"latch-{session}"]


def test_attach_inside_the_persons_tmux(box):
    session = line_reader(box, ["--tmux"])
    box.tmux("-f", "/dev/null", "new-session", "-d", "-s", "desk", "sh")
    box.tmux("send-keys", "-t", "desk", f"{BINARY} attach {session}", "Enter")
    eventually(lambda: "READY" in box.tmux("capture-pane", "-p", "-t", "desk"))
    box.tmux("send-keys", "-t", "desk", "hello", "Enter")
    eventually(lambda: "GOT 'hello'" in box.tmux("capture-pane", "-p", "-t", "desk"))


def test_read_only_attach_drops_keys(box):
    session = line_reader(box, ["--tmux"])
    with box.terminal("attach", session, "--read-only") as person:
        person.see("READY")
        person.see("read-only")
        person.type(b"hello\r")
        assert person.leave() == 0
    screen = box.ok("output", session, "--screen")
    assert "READY" in screen and "hello" not in screen and "GOT" not in screen


def test_attach_needs_a_tmux_session(box):
    session = box.start("cat")
    assert "--tmux" in attach_fails(box, session)
    assert box.rpc("attach", session_id=session)["code"] == "unsupported"


def test_attach_to_an_unknown_id(box):
    box.start("cat")
    assert "'ab123456' not found" in attach_fails(box, "ab123456")


def test_attach_never_starts_a_daemon(box):
    assert "No daemon" in attach_fails(box, "ab123456")
    assert box.daemon_pid() is None and not box.processes()


def test_attach_needs_a_terminal(box):
    session = line_reader(box, ["--tmux"])
    assert "terminal" in assert_clean_failure(box.run("attach", session))
    assert box.json("attach", session, code=1)["code"] == "usage"
    # The flag is rejected in a terminal too, where it would mix with the screen.
    assert '"code":"usage"' in attach_fails(box, session, "--json")


def test_attach_refuses_to_nest_in_a_latch_session(box):
    target = line_reader(box, ["--tmux"])
    env = {"LATCH_AGENT": None, "LATCH_RS_SOCKET": None}
    command = f"sh -c '{BINARY} --agent {box.agent} attach {target}; echo CODE=$?; cat'"
    outer = box.start(command, "--tmux", "--expect", r"CODE=\d", env=env | box.env)
    screen = box.ok("output", outer, "--screen")
    assert "CODE=1" in screen and "another terminal" in screen


def test_attach_explains_a_daemon_that_predates_it(box):
    requests, text = ask_daemon(
        box, lambda env: attach_fails(box, "ab123456", env=env)
    )
    assert requests == [{"action": "attach", "session_id": "ab123456"}]
    assert "latch daemon stop" in text


def test_mcp_setup_resumes_after_settings_lock_is_released(box):
    target = box.home / "settings.json"
    policy = box.home / "policy.json"
    policy.write_text(
        json.dumps({"programs": {"echo": {"argv": ["/usr/bin/cat"], "cwd": str(box.home)}}})
    )
    fd = os.open(box.home, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with box.popen(
            "--json", "mcp-setup", "pi", "--file", target, "--config", policy, "--apply"
        ) as client:
            try:
                with pytest.raises(subprocess.TimeoutExpired):
                    client.communicate(timeout=0.2)
                assert not target.exists()
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
            try:
                stdout, stderr = client.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                client.kill()
                raise
        assert client.returncode == 0, stderr
        result = json.loads(stdout)
        assert result["v"] == 1 and result["ok"] and result["status"] == "applied"
        assert target.is_file()
    finally:
        os.close(fd)
