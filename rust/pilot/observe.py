#!/usr/bin/python3 -I
"""Installed only in a disposable project. Preserve the adapter's stdout and status."""

import json
from pathlib import Path
import subprocess
import sys


def environment(root):
    return {
        "HOME": str(root),
        "TMPDIR": str(root),
        "TMUX_TMPDIR": str(root),
        "LANG": "C.UTF-8",
        "PATH": "/usr/bin:/bin",
        "TERM": "xterm",
        "SHELL": "/bin/bash",
    }


def main():
    root = Path(__file__).resolve().parents[2]
    args = sys.argv[1:]
    result = subprocess.run(
        [root / "adapter", *args], env=environment(root), stdout=subprocess.PIPE
    )
    sys.stdout.buffer.write(result.stdout)
    try:
        data = json.loads(result.stdout)
    except ValueError:
        data = {}
    with (root / "events").open("a") as log:
        print(json.dumps([args, result.returncode, data]), file=log)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
