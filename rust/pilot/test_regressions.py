"""Terminal output and wait regressions using the private pilot sandbox."""

import re
import shlex
import shutil

import pytest

from sandbox import Sandbox


def session_id(result):
    match = re.search(r"Session ID: ([0-9a-f]{8})", result.stdout)
    assert match, result.stdout + result.stderr
    return match.group(1)


def test_application_output_prints_literally():
    text = "[info] hello :rocket:\t[/custom] " + "long" * 40
    with Sandbox() as box:
        command = shlex.join(["sh", "-c", f"printf '%s\\n' {shlex.quote(text)}"])
        started = box.run("run", command, "--expect", "rocket")
        started.check_returncode()
        assert text in started.stdout.splitlines()

        cat = box.run("run", "cat")
        cat.check_returncode()
        sid = session_id(cat)
        box.run("send", sid, text, "--enter").check_returncode()
        out = box.run("output", sid)
        out.check_returncode()
        assert text in out.stdout.splitlines()

        box.run("send", sid, text, "--enter").check_returncode()
        waited = box.run("expect", sid, "rocket")
        waited.check_returncode()
        assert text in waited.stdout.splitlines()


def test_invalid_regex_cannot_start_process_or_drain_output():
    with Sandbox() as box:
        marker = box.home / "started"
        invalid = box.run("run", f"touch {marker}", "--expect", "[", timeout=5)
        diagnostic = invalid.stdout + invalid.stderr
        assert invalid.returncode == 1
        assert "Invalid regex" in diagnostic and "Traceback" not in diagnostic
        assert "Session ID:" not in diagnostic
        assert "No active sessions" in box.run("sessions").stdout
        assert not marker.exists()

        cat = box.run("run", "cat")
        cat.check_returncode()
        sid = session_id(cat)
        box.run("send", sid, "PENDING", "--enter").check_returncode()
        invalid = box.run("expect", sid, "[", timeout=5)
        diagnostic = invalid.stdout + invalid.stderr
        assert invalid.returncode == 1
        assert "Invalid regex" in diagnostic and "Traceback" not in diagnostic
        assert "PENDING" in box.run("output", sid).stdout.splitlines()


@pytest.mark.parametrize("backend", [(), ("--tmux",)], ids=["pty", "tmux"])
def test_dead_wait_returns_eof_and_preserves_final_output(backend):
    if backend and not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    with Sandbox() as box:
        started = box.run(
            "run", *backend, "printf FINAL", "--expect", "NEVER", timeout=5
        )
        sid = session_id(started)
        assert started.returncode == 1
        assert (
            "Session ended" in started.stdout and "still active" not in started.stdout
        )
        assert "FINAL" in started.stdout.partition("Captured before EOF:")[2]

        waited = box.run("expect", sid, "NEVER", timeout=5)
        assert waited.returncode == 1
        assert "Session ended" in waited.stdout and "still active" not in waited.stdout
        assert f"{sid}  printf FINAL  dead" in box.run("sessions").stdout

        matched = box.run(
            "run", *backend, "printf FINAL", "--expect", "FINAL", timeout=5
        )
        matched.check_returncode()
        assert "FINAL" in matched.stdout.partition("Pattern found")[2]


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux unavailable")
@pytest.mark.parametrize("separator, matches", [(r"\r", False), (r"\n", True)])
def test_tmux_wait_matches_only_within_one_snapshot(separator, matches):
    with Sandbox() as box:
        command = (
            f"sh -c 'printf STEP1; sleep 0.8; printf \"{separator}STEP2\"; sleep 3'"
        )
        started = box.run(
            "run", "--tmux", command, "--expect", r"STEP1\s+STEP2", "--timeout", "2"
        )
        started.check_returncode()
        label = "Pattern found" if matches else "Captured before timeout:"
        capture = started.stdout.partition(label)[2]
        assert "STEP2" in capture, started.stdout
        # A redraw replaces what was captured before it.
        assert ("STEP1" in capture) == matches, started.stdout
        assert ("Pattern found" in started.stdout) == matches
