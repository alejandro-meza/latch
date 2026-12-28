"""Exercise the native PTY through a private daemon with no tmux on PATH."""

from pathlib import Path
import time

import pytest

from sandbox import BIN, Sandbox


@pytest.fixture
def pty_box():
    with Sandbox(start=False) as box:
        empty_path = box.home / "bin"
        empty_path.mkdir()
        box.env["PATH"] = str(empty_path)
        box.start()
        yield box


def start(box, script):
    (box.home / "child.py").write_text(script)
    return box.rpc("new", command=f"{BIN / 'python'} child.py")["session_id"]


def wait_until(condition, message):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, message
        time.sleep(0.02)


def pty_master_count(box):
    count = 0
    for fd in Path(f"/proc/{box.daemon.pid}/fd").iterdir():
        try:
            count += fd.readlink().name == "ptmx"
        except FileNotFoundError:
            # RPC workers can close their sockets during the scan.
            pass
    return count


def test_output_drains_queued_burst_once(pty_box):
    box = pty_box
    burst = "0123456789" * 500 + "BURST END"
    (box.home / "burst").write_bytes(burst.encode())
    ready = box.home / "ready"
    session = start(
        box,
        "import sys\n"
        "from pathlib import Path\n"
        "sys.stdout.buffer.write(Path('burst').read_bytes())\n"
        "sys.stdout.buffer.flush()\n"
        "Path('ready').touch()\n"
        "sys.stdin.readline()\n",
    )
    wait_until(ready.exists, "child did not finish writing the burst")
    assert box.rpc("output", session_id=session) == {"output": burst}
    assert box.rpc("output", session_id=session) == {"output": ""}


def test_wait_drains_large_fast_exit_exactly_once(pty_box):
    box = pty_box
    payload = ("0123456789 ñ✓" * 32_768) + "TAIL MARKER"
    (box.home / "payload").write_bytes(payload.encode())
    session = start(
        box,
        "import sys\n"
        "from pathlib import Path\n"
        "sys.stdout.buffer.write(Path('payload').read_bytes())\n",
    )
    capture = box.rpc("wait_for", session_id=session, pattern="TAIL MARKER", timeout=5)
    assert capture == {"found": True, "output": payload}
    eof = box.rpc("wait_for", session_id=session, pattern="NEVER", timeout=2)
    assert eof == {"found": False, "output": "", "reason": "eof"}


def test_unread_exit_closes_master_and_retains_final_bytes(pty_box):
    box = pty_box
    before = pty_master_count(box)
    ready = box.home / "child.pid"
    session = start(
        box,
        "import os\n"
        "from pathlib import Path\n"
        "Path('child.pid').write_text(str(os.getpid()))\n"
        "os.write(1, b'FINAL:\\xc3\\xb1\\xe2')\n",
    )
    wait_until(lambda: ready.exists() and ready.stat().st_size, "child did not start")
    pid = int(ready.read_text())
    wait_until(lambda: not Path(f"/proc/{pid}").exists(), "exited child was not reaped")
    wait_until(lambda: pty_master_count(box) == before, "exited PTY master stayed open")

    eof = box.rpc("wait_for", session_id=session, pattern="NEVER", timeout=2)
    assert eof == {"found": False, "output": "FINAL:ñ�", "reason": "eof"}
    assert box.rpc("output", session_id=session) == {"output": ""}


def test_kill_reaps_child_and_closes_master(pty_box):
    box = pty_box
    before = pty_master_count(box)
    ready = box.home / "child.pid"
    session = start(
        box,
        "import os, sys\n"
        "from pathlib import Path\n"
        "Path('child.pid').write_text(str(os.getpid()))\n"
        "sys.stdin.readline()\n",
    )
    wait_until(lambda: ready.exists() and ready.stat().st_size, "child did not start")
    pid = int(ready.read_text())
    assert pty_master_count(box) == before + 1
    assert box.rpc("kill", session_id=session) == {"ok": True}
    assert not Path(f"/proc/{pid}").exists()
    assert pty_master_count(box) == before
    assert box.rpc("list") == {"sessions": []}


def test_exec_failure_after_terminal_setup_is_reported(pty_box):
    executable = pty_box.home / "invalid-program"
    executable.write_text("not a binary or a script with an interpreter\n")
    executable.chmod(0o700)
    result = pty_box.rpc("new", command=str(executable))
    assert result["error"].startswith("could not execute ")
    assert pty_box.rpc("list") == {"sessions": []}
    assert pty_master_count(pty_box) == 0
