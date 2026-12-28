#!/usr/bin/python3 -I
"""Forward stdio to Rust and record only synthetic tool traffic for one trial."""

import json
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile


def record(line, incoming, pending, log):
    msg = json.loads(line)
    key = msg.get("id")
    if incoming:
        if msg.get("method") != "tools/call":
            return
        params = msg["params"]
        pending.add(key)
        event = ["call", key, params["name"], params.get("arguments", {})]
    elif key in pending:
        pending.remove(key)
        result = msg.get("result", {})
        event = [
            "result",
            key,
            None if result.get("isError") else result.get("structuredContent"),
        ]
    elif msg.get("result", {}).get("serverInfo", {}).get("name") == "latch-rs":
        event = ["connected"]
    else:
        return
    print(json.dumps(event), file=log, flush=True)


def main():
    root = Path(__file__).parent
    env = {
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "TMUX_TMPDIR": "/tmp",
        "PATH": "/usr/bin:/bin",
    }
    with (
        tempfile.NamedTemporaryFile(mode="w", dir=root / "logs", delete=False) as log,
        selectors.DefaultSelector() as poll,
        subprocess.Popen(
            [root / "latch-rs", *sys.argv[1:]],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as server,
    ):
        pending = set()
        poll.register(sys.stdin.buffer.raw, selectors.EVENT_READ, server.stdin)
        poll.register(server.stdout.raw, selectors.EVENT_READ, sys.stdout.buffer)
        try:
            while True:
                for key, _ in poll.select():
                    line = key.fileobj.readline()
                    if not line:
                        return
                    record(line, key.data is server.stdin, pending, log)
                    key.data.write(line)
                    key.data.flush()
        finally:
            server.stdin.close()
            try:
                server.wait(timeout=3)
            except subprocess.TimeoutExpired:
                server.kill()


if __name__ == "__main__":
    main()
