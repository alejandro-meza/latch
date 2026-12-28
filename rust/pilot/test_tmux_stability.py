"""Exercise the native tmux backend against a disposable server."""

import hashlib
import shlex
import shutil

import pytest

from sandbox import BIN, Sandbox


pytestmark = pytest.mark.skipif(
    shutil.which("tmux", path="/usr/bin:/bin") is None, reason="tmux unavailable"
)


@pytest.fixture
def box():
    with Sandbox() as sandbox:
        yield sandbox


def start(box, command, **fields):
    result = box.rpc("new", command=command, backend="tmux", env=box.env, **fields)
    assert "session_id" in result, result
    return result["session_id"]


def wait_for(box, sid, pattern):
    return box.rpc("wait_for", session_id=sid, pattern=pattern, timeout=3)


def tmux(box, *args):
    result = box.run("-L", "latch-drive", *args, client="tmux")
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ("--\0ñ🙂\\;\t\x1b[B\r", b"--\0" + "ñ🙂\\;".encode() + b"\t\x1b[B\r"),
        ("a" * 8191 + "ñ🙂;" * 10000, ("a" * 8191 + "ñ🙂;" * 10000).encode()),
    ],
    ids=["nul-and-controls", "long-utf8"],
)
def test_literal_input_arrives_byte_for_byte(box, keys, expected):
    reader = [
        str(BIN / "python"),
        "-c",
        "import hashlib, sys, tty; tty.setraw(0); print('READY', flush=True); "
        f"data = sys.stdin.buffer.read({len(expected)}); "
        "print(hashlib.sha256(data).hexdigest(), flush=True)",
    ]
    sid = start(box, shlex.join(reader))
    assert wait_for(box, sid, "READY")["found"]
    assert box.rpc("send", session_id=sid, keys=keys) == {"ok": True}
    expected_digest = hashlib.sha256(expected).hexdigest()
    result = wait_for(box, sid, expected_digest)
    assert result["found"], result


def test_fast_exit_preserves_final_output_and_rejects_send(box):
    cwd = box.home / "work #{session_name};"
    cwd.mkdir()
    for status in (0, 7, 127):
        marker = f"FINAL-{status}-✓"
        sid = start(
            box,
            f"printf '%s:%s' {shlex.quote(marker)} \"$PWD\"; exit {status}",
            cwd=str(cwd),
        )
        result = wait_for(box, sid, "^NEVER$")
        assert result == {
            "found": False,
            "reason": "eof",
            "output": f"{marker}:{cwd}\n",
        }
        assert box.rpc("alive", session_id=sid) == {"alive": False}
        sent = box.rpc("send", session_id=sid, keys="ignored")
        assert "error" in sent, sent


def test_invalid_command_does_not_start_a_server(box):
    result = box.rpc("new", command="printf nope\0", backend="tmux", env=box.env)
    assert "error" in result, result
    server = box.run("-L", "latch-drive", "list-sessions", client="tmux")
    assert server.returncode != 0, server.stdout
    assert box.rpc("list") == {"sessions": []}
    assert not list((box.home / ".latch/env").glob("*.json"))
    sid = start(box, "printf CREATED")
    assert wait_for(box, sid, "CREATED")["found"]


def test_restart_adopts_the_original_pane_once(box):
    # Move an older unrelated pane before the managed pane in the window.
    older = tmux(
        box, "new-session", "-dPs", "unrelated", "-F", "#{pane_id}", "sleep infinity"
    )
    command = "cat # recovery ✓\n# second line"
    sid = start(box, command)
    managed = tmux(box, "display-message", "-p", "-t", f"latch-{sid}", "#{pane_id}")
    tmux(box, "join-pane", "-bd", "-s", older, "-t", managed)
    empty = start(box, "")
    legacy = "ab00d123"
    tmux(box, "new-session", "-ds", f"latch-{legacy}", "cat")

    box.daemon.terminate()
    box.daemon.wait(timeout=5)
    box.start()

    rows = box.rpc("list")["sessions"]
    assert len(rows) == 3, rows
    by_id = {row["id"]: row for row in rows}
    assert by_id[sid]["command"] == command and by_id[sid]["alive"]
    assert by_id[empty]["command"] == "" and not by_id[empty]["alive"]
    assert by_id[legacy]["command"] == "cat" and by_id[legacy]["alive"]
    assert all(row["adopted"] for row in rows)
    assert box.rpc("sendline", session_id=sid, line="RECOVERED") == {"ok": True}
    assert wait_for(box, sid, "RECOVERED")["found"]
    assert box.rpc("kill", session_id=sid) == {"ok": True}
    assert {row["id"] for row in box.rpc("list")["sessions"]} == {empty, legacy}
