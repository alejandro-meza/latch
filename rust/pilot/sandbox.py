"""Private, disposable daemon and tmux namespace for the pilot (Linux)."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
# The programs under test use the interpreter that runs the suite.
BIN = Path(sys.executable).parent
RUST = Path(
    os.environ.get("LATCH_PILOT_BINARY", ROOT / "rust/target/release/latch-rs")
).resolve()


class Sandbox:
    def __init__(self, *, start=True):
        self.auto_start = start
        self.daemon = None

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lrs-", dir="/tmp")
        self.home = Path(self.tmp.name)
        self.sock = self.home / ".latch/latch.sock"
        self.env = {
            "HOME": str(self.home),
            "TMPDIR": str(self.home),
            "TMUX_TMPDIR": str(self.home),
            "PATH": f"{BIN}:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "SHELL": "/bin/bash",
            "TERM": "xterm-256color",
            "COLUMNS": "120",
            "LINES": "40",
            "NO_COLOR": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "LATCH_RS_SOCKET": str(self.sock),
        }
        try:
            if self.auto_start:
                self.start()
            return self
        except BaseException:
            self.close()
            raise

    def run(self, *args, client=RUST, timeout=15, env=None, cwd=None, text=True):
        return subprocess.run(
            [client, *args],
            cwd=cwd or self.home,
            env=self.env if env is None else env,
            timeout=timeout,
            capture_output=True,
            text=text,
        )

    def rpc(self, action, **fields):
        """Send one request directly to this sandbox, without CLI conversions."""
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(8)
            client.connect(str(self.sock))
            client.sendall(json.dumps({"action": action, **fields}).encode())
            client.shutdown(socket.SHUT_WR)
            with client.makefile("rb") as response:
                return json.load(response)

    def start(self):
        if self.daemon is not None and self.daemon.poll() is None:
            raise RuntimeError("Test daemon already active")
        self.sock.parent.mkdir(mode=0o700, exist_ok=True)
        log = self.sock.parent / "daemon.log"
        with log.open("ab") as output:
            self.daemon = subprocess.Popen(
                [RUST, "__daemon"],
                cwd=self.home,
                env={**self.env, "DAEMON_ONLY": "synthetic", "FOO": "daemon"},
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                start_new_session=True,
            )
        until = time.monotonic() + 8
        while self.daemon.poll() is None and time.monotonic() < until:
            try:
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.settimeout(1)
                    sock.connect(str(self.sock))
                    sock.sendall(b'{"action":"ping"}')
                    sock.shutdown(socket.SHUT_WR)
                    with sock.makefile("rb") as reader:
                        if json.load(reader) == {"pong": True}:
                            return
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.02)
        raise RuntimeError(log.read_text()[-1000:])

    def close(self):
        try:
            if self.daemon is not None and self.daemon.poll() is None:
                self.daemon.terminate()
                try:
                    self.daemon.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.daemon.kill()
                    self.daemon.wait(timeout=3)
            if shutil.which("tmux", path=self.env["PATH"]):
                self.run("-L", "latch-drive", "kill-server", client="tmux")
        finally:
            self.tmp.cleanup()

    def __exit__(self, *_):
        self.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["demo"])
    parser.add_argument("--tmux", action="store_true")
    options = parser.parse_args()
    with Sandbox() as box:
        def demo(*args):
            result = box.run(*args)
            print(result.stdout, end="")
            result.check_returncode()
            return result.stdout

        demo("version")
        demo("sessions")
        started = demo("run", *(["--tmux"] if options.tmux else []), "cat")
        sid = re.search(r"Session ID: ([a-f0-9]{8})", started)[1]
        demo("send", sid, "hello", "--enter")
        demo("expect", sid, "hello", "--timeout", "3")
        demo("output", sid)
        demo("kill", sid)
