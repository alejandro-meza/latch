"""Client commands against a daemon on an explicit socket."""

from __future__ import annotations

import re
import shutil
import time
import subprocess

import pytest

from sandbox import RUST, Sandbox


SESSION_ID = re.compile(r"Session ID:\s*([A-Za-z0-9]{8})")


def sid(output: str) -> str:
    match = SESSION_ID.search(output)
    assert match, f"session ID missing from output: {output!r}"
    return match.group(1)


def cli(s: Sandbox, *args: str, **kwargs):
    result = s.run(*args, timeout=15, **kwargs)
    assert "Traceback (most recent call last)" not in result.stdout + result.stderr
    return result


@pytest.mark.parametrize("backend", [(), ("--tmux",)])
def test_send_during_pending_wait(backend):
    with Sandbox() as box:
        session = sid(cli(box, "run", *backend, "cat").stdout)
        with subprocess.Popen(
            [RUST, "expect", session, "HELLO", "--timeout", "3"],
            env=box.env,
            cwd=box.home,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as waiter:
            time.sleep(0.15)
            assert waiter.poll() is None
            cli(box, "send", session, "HELLO", "--enter").check_returncode()
            out, err = waiter.communicate(timeout=4)
            assert (
                waiter.returncode == 0 and "HELLO" in out.partition("Pattern found")[2]
            ), (out, err)
        assert "(no new output)" in cli(box, "output", session).stdout
        cli(box, "kill", session).check_returncode()


def test_native_controlling_pty_ctrl_c_without_echo():
    with Sandbox() as box:
        command = "sh -c 'test -t 0 && test -t 1 && test -t 2 && tty </dev/tty && echo READY && exec cat'"
        started = cli(box, "run", command, "--expect", "READY", "--timeout", "3")
        assert (
            "Pattern found" in started.stdout
            and "/dev/tty" in started.stdout.partition("Pattern found")[2]
        )
        session = sid(started.stdout)
        cli(box, "send", session, "PRIVATE_INPUT").check_returncode()
        cli(box, "send", session, r"\x03").check_returncode()
        ended = cli(box, "expect", session, "MISSING", "--timeout", "2")
        assert ended.returncode == 1 and "Session ended" in ended.stdout
        assert "PRIVATE_INPUT" not in ended.stdout
        cli(box, "kill", session).check_returncode()


def test_native_tmux_arrow_key_menu():
    pytest.importorskip("questionary")
    with Sandbox() as box:
        (box.home / "menu.py").write_text(
            "import questionary\n"
            'answer = questionary.select("Pick:", choices=["alpha","beta","gamma"]).ask()\n'
            'print(f"PICKED:{answer}")\n'
        )
        started = cli(
            box,
            "run",
            "--tmux",
            "python3 menu.py",
            "--expect",
            "Pick:",
            "--timeout",
            "5",
        )
        assert "Pattern found" in started.stdout, started.stdout
        session = sid(started.stdout)
        cli(box, "send", session, r"\x1b[B\x1b[B", "--enter").check_returncode()
        selected = cli(box, "expect", session, "PICKED:gamma", "--timeout", "5")
        assert selected.returncode == 0, selected.stdout
        cli(box, "kill", session).check_returncode()


@pytest.mark.parametrize("backend", [(), ("--tmux",)])
def test_native_daemon_preserves_caller_environment_and_cwd(backend):
    if backend and not shutil.which("tmux", path="/usr/bin:/bin"):
        pytest.skip("tmux unavailable")
    with Sandbox() as s:
        caller = s.home / "caller"
        work = caller / "work"
        work.mkdir(parents=True)
        env = {**s.env, "FOO": "caller", "ONLY_CALLER": "present"}
        command = """sh -c 'echo "PWD=$PWD FOO=$FOO ONLY_CALLER=$ONLY_CALLER DAEMON_ONLY=$DAEMON_ONLY"; sleep 1'"""
        result = cli(
            s,
            "run",
            *backend,
            command,
            "--cwd",
            "work",
            "--expect",
            "ONLY_CALLER=present",
            "--timeout",
            "5",
            cwd=caller,
            env=env,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert (
            f"PWD={work} FOO=caller ONLY_CALLER=present DAEMON_ONLY="
            in result.stdout.splitlines()
        )
        cli(s, "kill", sid(result.stdout))


def test_native_tmux_adoption_survives_daemon_crash_and_remains_operable():
    if not shutil.which("tmux", path="/usr/bin:/bin"):
        pytest.skip("tmux unavailable")
    with Sandbox() as s:
        started = cli(s, "run", "--tmux", "cat")
        assert started.returncode == 0, started.stdout + started.stderr
        session = sid(started.stdout)
        s.daemon.kill()
        s.daemon.wait(timeout=3)
        s.start()

        deadline = time.monotonic() + 5
        listing = ""
        while time.monotonic() < deadline:
            listing = cli(s, "sessions").stdout
            if f"{session}  cat  alive  (tmux, adopted)" in listing:
                break
            time.sleep(0.05)
        assert f"{session}  cat  alive  (tmux, adopted)" in listing
        assert (
            cli(s, "send", session, "AFTER_ADOPTION", "--enter").returncode == 0
        )
        matched = cli(s, "expect", session, "AFTER_ADOPTION", "--timeout", "5")
        assert matched.returncode == 0, matched.stdout + matched.stderr
        cli(s, "kill", session)
