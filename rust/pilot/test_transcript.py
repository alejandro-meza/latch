"""The text output of a whole session, compared with a fixed transcript."""

import re

import pytest

from sandbox import Sandbox

# Without echo, the marker appears exactly once in the reply.
COMMAND = "sh -c 'stty -echo; echo ready; exec cat'"
MARKER = "pilot_marker"


def transcript(backend):
    """Run each command once and replace the session ID."""
    flags = ["--tmux"] if backend == "tmux" else []
    with Sandbox() as box:
        start = box.run("run", *flags, COMMAND, "--expect", "ready")
        sid = re.search(r"Session ID: ([a-f0-9]{8})\b", start.stdout)[1]
        results = [start]
        for args in (
            ("sessions",),
            ("send", sid, MARKER, "--enter"),
            ("expect", sid, MARKER, "--timeout", "3"),
            ("output", sid),
            ("kill", sid),
            ("sessions",),
        ):
            results.append(box.run(*args))
    assert [(r.returncode, r.stderr) for r in results] == [(0, "")] * len(results)
    return [r.stdout.replace(sid, "<ID>") for r in results]


@pytest.mark.parametrize("backend", ["pty", "tmux"])
def test_transcript(backend):
    kind = "tmux pane" if backend == "tmux" else "PTY session"
    assert transcript(backend) == [
        f"""
Starting {kind}: {COMMAND}
  ✓ Session <ID> started
  Waiting for: 'ready'
  ✓ Pattern found
ready


  Session ID: <ID>

""",
        f"""
  <ID>  {COMMAND}  alive  ({backend})

""",
        "  ✓ Sent to <ID>\n",
        f"""
  Waiting for '{MARKER}' in session <ID>
  ✓ Pattern found
{MARKER}


""",
        "(no new output)\n",
        """
  ✓ Session <ID> terminated.

""",
        """
No active sessions.

""",
    ]
