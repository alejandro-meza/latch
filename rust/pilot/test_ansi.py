"""ANSI cleaning of the shared corpus and of real prompts, through the daemon."""

import json
from pathlib import Path
import shlex
import time

import pytest

from sandbox import BIN, Sandbox

# The Rust unit tests in rust/src/session.rs read the same file.
CORPUS = json.loads((Path(__file__).parent / "ansi_corpus.json").read_text())
PROMPT = r"(?m)^>>> ?$"
MODERN_PROMPT = "\x1b[?2004h\x1b[?1h\x1b=\x1b[?25l>>> \x1b[?12l\x1b[?25h"


def emit(box, *parts):
    """Start a program that writes each part unchanged, with a pause in between."""
    script = box.home / "emit.py"
    script.write_text(
        "import json, os, sys, time, tty\n"
        "tty.setraw(1)\n"
        "for part in json.loads(sys.argv[1]):\n"
        "    os.write(1, part.encode())\n"
        "    time.sleep(0.3)\n"
        "time.sleep(30)\n"
    )
    command = shlex.join([str(BIN / "python"), str(script), json.dumps(parts)])
    return box.rpc("new", command=command)["session_id"]


def read_clean(box, sid):
    until = time.monotonic() + 5
    while time.monotonic() < until:
        text = box.rpc("output", session_id=sid, strip_ansi=True)["output"]
        if text:
            return text
    raise AssertionError("No output")


def test_output_cleans_the_corpus():
    with Sandbox() as box:
        for case in CORPUS:
            # Visible text first, so a case that cleans to nothing is still observable.
            sid = emit(box, "start|" + case["raw"])
            assert read_clean(box, sid) == "start|" + case["clean"], case["name"]
            box.rpc("kill", session_id=sid)


@pytest.mark.parametrize(
    "parts",
    [
        (MODERN_PROMPT,),
        ("\x1b[?2004h\x1b[?1", "h\x1b", "=\x1b[?25l>>> \x1b[?12l\x1b[?25h"),
        ("\x1b]0;>>> ", "title\x1b", "\\" + MODERN_PROMPT),
    ],
    ids=["whole", "split-csi", "split-osc"],
)
def test_wait_matches_a_modern_prompt(parts):
    with Sandbox() as box:
        sid = emit(box, *parts)
        reply = box.rpc(
            "wait_for", session_id=sid, pattern=PROMPT, timeout=5, strip_ansi=True
        )
        assert reply["found"], reply
        # Cleaning only affects matching. The capture stays raw and complete up to the match.
        assert "".join(parts).startswith(reply["output"])
        assert "\x1b=\x1b[?25l>>> " in reply["output"]


def test_wait_without_cleaning_matches_raw_text():
    with Sandbox() as box:
        sid = emit(box, MODERN_PROMPT)
        reply = box.rpc("wait_for", session_id=sid, pattern=PROMPT, timeout=1)
        assert reply == {"found": False, "output": MODERN_PROMPT}
