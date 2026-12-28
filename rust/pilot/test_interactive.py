"""Interactive CLI coverage, one process per command, in a private sandbox."""

from __future__ import annotations

import re
import shutil
import socket
import threading
import json

import pytest

from sandbox import ROOT, Sandbox


SESSION_ID = re.compile(r"Session ID:\s*([A-Za-z0-9]{8})")


def run(s: Sandbox, *args: str, **kwargs):
    result = s.run(*args, timeout=15, **kwargs)
    assert "Traceback (most recent call last)" not in result.stdout + result.stderr
    return result


def session_id(output: str) -> str:
    match = SESSION_ID.search(output)
    assert match, f"session ID missing from output: {output!r}"
    return match.group(1)


def kill(s: Sandbox, sid: str) -> None:
    run(s, "kill", sid)


def listed(s: Sandbox) -> str:
    result = run(s, "sessions")
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_send_output_escape_raw_enter_fast_reply_and_ansi():
    with Sandbox() as s:
        sid = None
        try:
            started = run(s, "run", "cat")
            assert started.returncode == 0, started.stderr
            sid = session_id(started.stdout)

            sent = run(s, "send", sid, r"line\nwith-newline", "--enter")
            assert sent.returncode == 0, sent.stderr
            assert "line" not in sent.stdout
            got = run(s, "expect", sid, "with-newline", "--timeout", "5")
            assert got.returncode == 0, got.stdout + got.stderr
            assert "line\nwith-newline" in got.stdout

            raw_text = "RAW\\nLITERAL"
            assert (
                run(s, "send", sid, raw_text, "--raw", "--enter").returncode
                == 0
            )
            got_raw = run(s, "expect", sid, "RAW", "--timeout", "5")
            assert got_raw.returncode == 0, got_raw.stdout + got_raw.stderr
            assert raw_text in got_raw.stdout

            # A fast response must remain available to expect after send returns.
            assert run(s, "send", sid, "FAST_REPLY", "--enter").returncode == 0
            fast = run(s, "expect", sid, "FAST_REPLY", "--timeout", "5")
            assert fast.returncode == 0, fast.stdout + fast.stderr
            assert "FAST_REPLY" in fast.stdout.partition("Pattern found")[2]
            assert "(no new output)" in run(s, "output", sid).stdout

            # Startup output is drained by `run`; stimulate the session after it returns.
            ansi = run(s, "run", "cat")
            ansi_id = session_id(ansi.stdout)
            try:
                assert (
                    run(
                        s,
                        "send",
                        ansi_id,
                        r"\x1b[32mANSI_MARK\x1b[0m",
                        "--enter",
                    ).returncode
                    == 0
                )
                out = run(s, "output", ansi_id, "--strip-ansi")
                assert out.returncode == 0, out.stderr
                assert out.stdout.strip() == "ANSI_MARK"
            finally:
                kill(s, ansi_id)
        finally:
            if sid:
                kill(s, sid)


def test_tmux_session_across_invocations():
    if shutil.which("tmux") is None:
        pytest.skip("tmux unavailable")
    with Sandbox() as s:
        started = run(s, "run", "--tmux", "cat")
        assert started.returncode == 0, started.stderr
        sid = session_id(started.stdout)
        try:
            assert len(sid) == 8
            assert sid in listed(s)
            assert "tmux" in listed(s).lower()
            assert run(s, "send", sid, "FROM_CLIENT", "--enter").returncode == 0
            matched = run(s, "expect", sid, "FROM_CLIENT", "--timeout", "5")
            assert matched.returncode == 0, matched.stdout + matched.stderr
            assert run(s, "kill", sid).returncode == 0
            assert sid not in listed(s)
        finally:
            if sid in listed(s):
                kill(s, sid)


def test_independent_sessions_and_close_only_a():
    with Sandbox() as s:
        a = b = None
        try:
            a = session_id(run(s, "run", "cat").stdout)
            b = session_id(run(s, "run", "cat").stdout)
            assert run(s, "send", a, "ONLY_A", "--enter").returncode == 0
            assert run(s, "send", b, "ONLY_B", "--enter").returncode == 0
            out_a = run(s, "expect", a, "ONLY_A", "--timeout", "5")
            out_b = run(s, "expect", b, "ONLY_B", "--timeout", "5")
            assert out_a.returncode == out_b.returncode == 0
            assert "ONLY_B" not in out_a.stdout and "ONLY_A" not in out_b.stdout
            kill(s, a)
            a = None
            assert b in listed(s)
            assert run(s, "send", b, "B_STILL_LIVE", "--enter").returncode == 0
            assert (
                run(s, "expect", b, "B_STILL_LIVE", "--timeout", "5").returncode
                == 0
            )
        finally:
            for sid in (a, b):
                if sid:
                    kill(s, sid)


@pytest.mark.parametrize("backend", [(), ("--tmux",)])
def test_caller_context_relative_cwd_and_terminal_env(backend):
    if backend and shutil.which("tmux") is None:
        pytest.skip("tmux unavailable")
    with Sandbox() as s:
        caller = s.home / "caller"
        caller.mkdir()
        (caller / "work").mkdir()
        env = {
            **s.env,
            "FOO": "caller",
            "ONLY_CALLER": "yes",
            "TMUX": "caller-tmux",
            "TMUX_PANE": "%88",
            "COLUMNS": "99",
            "LINES": "44",
        }
        command = 'sh -c \'printf "PWD=%s FOO=%s ONLY_CALLER=%s DAEMON_ONLY=%s CALLER_TMUX=%s CALLER_PANE=%s CALLER_COLUMNS=%s CALLER_LINES=%s\\n" "$PWD" "$FOO" "$ONLY_CALLER" "$DAEMON_ONLY" "$TMUX" "$TMUX_PANE" "$COLUMNS" "$LINES"; sleep 2\''
        proc = run(
            s,
            "run",
            *backend,
            command,
            "--cwd",
            "work",
            "--expect",
            "PWD=",
            "--timeout",
            "5",
            cwd=caller,
            env=env,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        body = next(
            (line for line in proc.stdout.splitlines() if line.startswith("PWD=")), ""
        )
        assert body, proc.stdout
        assert f"PWD={caller / 'work'}" in body
        assert "FOO=caller" in body and "ONLY_CALLER=yes" in body
        assert "DAEMON_ONLY=" in body and "DAEMON_ONLY=synthetic" not in body
        assert "CALLER_TMUX=caller-tmux" not in body and "CALLER_PANE=%88" not in body
        assert "CALLER_COLUMNS=99" not in body and "CALLER_LINES=44" not in body
        sid = session_id(proc.stdout)
        kill(s, sid)


def test_caller_context_default_and_missing_cwd():
    with Sandbox() as s:
        default = run(
            s,
            "run",
            "pwd",
            "--expect",
            re.escape(str(ROOT)),
            "--timeout",
            "5",
            cwd=ROOT,
        )
        assert default.returncode == 0, default.stdout + default.stderr
        assert str(ROOT) in default.stdout
        sid = session_id(default.stdout)
        kill(s, sid)

        missing = run(s, "run", "cat", "--cwd", "does-not-exist", cwd=s.home)
        assert missing.returncode == 1
        assert "Traceback" not in missing.stdout + missing.stderr


def test_run_timeout_and_expect_timeout_preserve_session_and_partial_capture():
    with Sandbox() as s:
        timed = run(s, "run", "cat", "--expect", "NEVER", "--timeout", "1")
        assert timed.returncode == 0, timed.stderr
        assert "Timeout" in timed.stdout and "still active" in timed.stdout
        sid = session_id(timed.stdout)
        try:
            assert sid in listed(s)
            run(s, "send", sid, "RESUME", "--enter").check_returncode()
            run(s, "expect", sid, "RESUME", "--timeout", "2").check_returncode()
            partial_id = session_id(run(s, "run", "cat").stdout)
            try:
                assert (
                    run(s, "send", partial_id, "PARTIAL", "--enter").returncode
                    == 0
                )
                waited = run(s, "expect", partial_id, "ABSENT", "--timeout", "1")
                assert waited.returncode == 2
                assert (
                    "Captured before timeout:" in waited.stdout
                    and "PARTIAL" in waited.stdout
                )
                assert partial_id in listed(s)
                run(
                    s, "send", partial_id, "ALIVE", "--enter"
                ).check_returncode()
                run(
                    s, "expect", partial_id, "ALIVE", "--timeout", "2"
                ).check_returncode()
            finally:
                kill(s, partial_id)
        finally:
            kill(s, sid)


def test_unknown_id_fails_without_success_message():
    with Sandbox() as s:
        gone = session_id(run(s, "run", "cat").stdout)
        kill(s, gone)
        result = run(s, "kill", gone)
        assert result.returncode == 1
        assert gone in result.stdout + result.stderr
        assert "Sent" not in result.stdout and "killed" not in result.stdout.lower()


@pytest.mark.parametrize("response", [b"", b'{"ok":'])
def test_wait_disconnect_eof_and_incomplete_json_no_retry(response):
    with Sandbox() as s:
        socket_path = s.home / "fake-rust.sock"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(socket_path))
        server.listen(2)
        requests = []

        def respond():
            conn, _ = server.accept()
            with conn:
                chunks = []
                while True:
                    data = conn.recv(4096)
                    if not data:
                        break
                    chunks.append(data)
                requests.append(b"".join(chunks))
                if response:
                    conn.sendall(response)
            # A second connection would be an unauthorized retry of the read.
            server.settimeout(0.3)
            try:
                extra, _ = server.accept()
                requests.append(b"retry")
                extra.close()
            except socket.timeout:
                pass
            finally:
                server.close()

        thread = threading.Thread(target=respond, daemon=True)
        thread.start()
        env = {**s.env, "LATCH_RS_SOCKET": str(socket_path)}
        result = run(s, "expect", "deadbeef", "NEVER", "--timeout", "1", env=env)
        thread.join(timeout=3)
        assert not thread.is_alive()
        assert len(requests) == 1
        assert json.loads(requests[0])["action"] == "wait_for"
        assert result.returncode == 1
        diagnostic = result.stdout + result.stderr
        assert "daemon.log" in diagnostic
        assert len([line for line in diagnostic.splitlines() if line.strip()]) == 1


def test_match_colored_output_and_startup_banner():
    with Sandbox() as s:
        started = run(
            s,
            "run",
            "sh -c 'echo READY; cat'",
            "--expect",
            "READY",
            "--timeout",
            "3",
        )
        assert started.returncode == 0
        assert "READY" in started.stdout.partition("Pattern found")[2].splitlines()
        sid = session_id(started.stdout)
        run(s, "send", sid, r"be\x1b[32mta\x1b[0m", "--enter").check_returncode()
        reply = run(s, "expect", sid, "beta", "--strip-ansi", "--timeout", "3")
        assert reply.returncode == 0
        assert "be\x1b[32mta\x1b[0m" in reply.stdout
        assert "(no new output)" in run(s, "output", sid).stdout


def test_sends_unicode_without_enter():
    with Sandbox() as s:
        sid = session_id(run(s, "run", "cat").stdout)
        run(s, "send", sid, r"ñandú\x0d").check_returncode()
        assert "ñandú" in run(s, "output", sid).stdout.splitlines()
