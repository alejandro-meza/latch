"""Black-box access to a Latch binary inside a private, disposable environment."""

import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import termios
import time

ROOT = Path(__file__).resolve().parents[2]
BINARY = Path(
    os.environ.get("LATCH_ACCEPTANCE_BINARY", ROOT / "rust/target/release/latch-rs")
).absolute()
SESSION_ID = re.compile(r"Session ID:\s+([0-9A-Za-z]{8})\b")
AGENT = "acceptance"


def eventually(probe, timeout=5, message="condition not met"):
    """Return the first truthy value of probe()."""
    until = time.monotonic() + timeout
    while True:
        value = probe()
        if value:
            return value
        if time.monotonic() > until:
            raise AssertionError(message)
        time.sleep(0.05)


def running(pid):
    """Tell a live process from a missing one or a zombie."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat.rpartition(")")[2].split()[0] != "Z"


class Sandbox:
    """One private home. By default the caller selects a named agent.

    Set `agent=None` to leave the target unset and use the default namespace.
    """

    def __init__(self, agent=AGENT):
        self.agent = agent

    def __enter__(self):
        # Directly under /tmp because Unix socket paths are limited to 107 bytes.
        self.home = Path(tempfile.mkdtemp(prefix="lac-", dir="/tmp"))
        self.namespace = self.home / ".latch-rs" / (self.agent or "default")
        self.state = self.namespace / ".latch"
        self.sock = self.state / "latch.sock"
        # Built from scratch: nothing of the user's environment gets through.
        self.env = {
            "HOME": str(self.home),
            "TMPDIR": str(self.home),
            "TMUX_TMPDIR": str(self.home),
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "SHELL": "/bin/sh",
            "TERM": "xterm-256color",
        }
        if self.agent:
            self.env["LATCH_AGENT"] = self.agent
        return self

    def __exit__(self, *_):
        self.close()

    # Processes and cleanup

    def processes(self):
        """List the processes whose HOME is this one or a namespace inside it."""
        homes = (f"HOME={self.home}\0".encode(), f"HOME={self.home}/".encode())
        found = []
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit():
                with contextlib.suppress(OSError):
                    environ = b"\0" + (entry / "environ").read_bytes()
                    if any(b"\0" + home in environ for home in homes):
                        found.append(int(entry.name))
        return [pid for pid in found if running(pid)]

    def close(self):
        try:
            # Address each server by the socket inside this home, never by name.
            for path in self.home.rglob("tmux-*/*"):
                if path.is_socket():
                    subprocess.run(
                        ["tmux", "-S", path, "kill-server"],
                        env=self.env,
                        capture_output=True,
                        timeout=10,
                    )
            for sig in (signal.SIGTERM, signal.SIGKILL):
                for pid in self.processes():
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, sig)
                until = time.monotonic() + 3
                while self.processes() and time.monotonic() < until:
                    time.sleep(0.02)
            assert not self.processes(), "the sandbox left processes behind"
        finally:
            shutil.rmtree(self.home, ignore_errors=True)

    # Client

    def environment(self, extra=None):
        """Merge extra variables. A value of None removes the variable."""
        merged = {**self.env, **(extra or {})}
        return {key: value for key, value in merged.items() if value is not None}

    def run(self, *args, env=None, cwd=None, timeout=30, binary=BINARY, umask=-1):
        return subprocess.run(
            [str(binary), *map(str, args)],
            env=self.environment(env),
            cwd=cwd or self.home,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="surrogateescape",
            timeout=timeout,
            umask=umask,
        )

    def popen(self, *args, env=None):
        return subprocess.Popen(
            [str(BINARY), *map(str, args)],
            env=self.environment(env),
            cwd=self.home,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    @contextlib.contextmanager
    def terminal(self, *args, env=None, size=(80, 24)):
        """Run the binary in a terminal of its own, as a person would."""
        terminal = Terminal([str(BINARY), *args], self.environment(env), self.home, size)
        try:
            yield terminal
        finally:
            terminal.close()

    def ok(self, *args, **options):
        result = self.run(*args, **options)
        assert result.returncode == 0, (args, result.stdout, result.stderr)
        return result.stdout

    def json(self, *args, code=0, **options):
        result = self.run("--json", *args, **options)
        assert result.returncode == code, (args, result.stdout, result.stderr)
        return json.loads(result.stdout)

    # Sessions

    def start(self, command, *flags, **options):
        """Create a session and return its ID."""
        output = self.ok("run", *flags, command, **options)
        match = SESSION_ID.search(output)
        assert match, output
        return match[1]

    def sessions(self, **options):
        return {
            item["id"]: item for item in self.json("sessions", **options)["sessions"]
        }

    def read(self, session, *flags):
        return self.json("output", session, *flags)["output"]

    def read_until(self, session, text, *flags, timeout=5):
        """Collect output across separate client processes until text appears."""
        seen = []

        def probe():
            seen.append(self.read(session, *flags))
            return text in "".join(seen)

        eventually(probe, timeout, f"{text!r} never appeared")
        return "".join(seen)

    def settle(self, session, *flags):
        """Drain pending output until two consecutive reads are empty."""
        quiet = 0
        until = time.monotonic() + 5
        while quiet < 2:
            assert time.monotonic() < until, "output never settled"
            quiet = 0 if self.read(session, *flags) else quiet + 1
            time.sleep(0.05)

    def script(self, name, source):
        """Write a program into the private home and return its path."""
        path = self.home / name
        path.write_text(source)
        return path

    def gate(self, *steps):
        """Return a shell command that performs each step once it is released.

        Release step N with `open_gate(N)`. Nothing is typed into the terminal,
        so no echo mixes with the output under test.
        """
        lines = []
        for number, step in enumerate(steps):
            gate = shlex.quote(str(self.home / f"gate-{number}"))
            lines.append(f"while [ ! -e {gate} ]; do sleep 0.05; done\n{step}")
        path = self.script("gated.sh", "\n".join([*lines, "exec sleep 300\n"]))
        return f"sh {path}"

    def open_gate(self, number=0):
        (self.home / f"gate-{number}").touch()

    # Daemon

    def daemon_pid(self):
        """Ask the kernel who listens on the socket. None without a daemon."""
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(5)
            try:
                client.connect(str(self.sock))
            except (FileNotFoundError, ConnectionRefusedError):
                return None
            size = struct.calcsize("3i")
            raw = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size)
            return struct.unpack("3i", raw)[0]

    def kill_daemon(self, sig=signal.SIGKILL):
        pid = self.daemon_pid()
        # Never signal a process that does not belong to this private home.
        assert pid in self.processes()
        os.kill(pid, sig)
        eventually(lambda: not running(pid), message="the daemon survived")
        return pid

    def rpc(self, action, **fields):
        """Send one request straight to the daemon, without the client."""
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(10)
            client.connect(str(self.sock))
            client.sendall(json.dumps({"action": action, **fields}).encode())
            client.shutdown(socket.SHUT_WR)
            with client.makefile("rb") as reader:
                return json.load(reader)

    # tmux

    def tmux(self, *args, dedicated=False, check=True):
        """Drive the private user server, or the one dedicated to Latch."""
        name = ["-L", "latch-drive"] if dedicated else []
        root = self.namespace if dedicated else self.home
        result = subprocess.run(
            ["tmux", *name, *args],
            env={**self.env, "TMUX_TMPDIR": str(root)},
            cwd=self.home,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if check:
            assert result.returncode == 0, (args, result.stderr)
        return result.stdout.strip()


class Terminal:
    """A process whose controlling terminal is driven by the test."""

    def __init__(self, command, env, cwd, size):
        self.seen = b""
        self.master, slave = os.openpty()
        columns, rows = size
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("4H", rows, columns, 0, 0))
        self.process = subprocess.Popen(
            ["/usr/bin/setsid", "--ctty", "--wait", *command],
            env=env,
            cwd=cwd,
            stdin=slave,
            stdout=slave,
            stderr=slave,
        )
        os.close(slave)

    def read(self, wait=0.05):
        """Return everything drawn so far, without escape sequences."""
        while select.select([self.master], [], [], wait)[0]:
            try:
                self.seen += os.read(self.master, 65536)
            except OSError:  # The process closed the terminal.
                break
        text = self.seen.decode(errors="replace")
        return re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|[ -/]+.|[^\[])", "", text)

    def see(self, text):
        eventually(
            lambda: text in self.read(), message=f"{text!r} not in {self.read()!r}"
        )

    def type(self, keys):
        # tmux takes keys that arrive together for a paste and ignores shortcuts.
        for key in keys:
            os.write(self.master, bytes([key]))
            time.sleep(0.02)

    def leave(self):
        """Press the key that detaches and return the exit code."""
        self.type(b"\x1d")
        return self.wait()

    def wait(self):
        eventually(
            lambda: (self.read(), self.process.poll() is not None)[1],
            message=f"still running: {self.read()!r}",
        )
        return self.process.returncode

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=5)
        os.close(self.master)


def path_without_tmux(box):
    """Create a PATH directory with a shell and no tmux."""
    tools = box.home / "tools"
    tools.mkdir()
    for name in ("sh", "cat", "sleep"):
        (tools / name).symlink_to(shutil.which(name, path="/usr/bin:/bin"))
    return str(tools)


def assert_clean_failure(result, code=1):
    """Expect a readable failure: the exit code and no panic or traceback."""
    text = result.stdout + result.stderr
    assert result.returncode == code, text
    assert text.strip()
    for noise in ("Traceback", "panicked", "RUST_BACKTRACE"):
        assert noise not in text
    return text


class Screen:
    """The binary in a terminal that is emulated by the private user tmux.

    Unlike `Terminal`, it shows what a person sees after every redraw.
    """

    def __init__(self, box, *args, env=None, size=(80, 24), cwd=None):
        self.box = box
        variables = box.environment({"TERM": "tmux-256color", **(env or {})})
        words = ["env", "-i", *(f"{key}={value}" for key, value in variables.items())]
        command = shlex.join([*words, str(BINARY), *args])
        # The shell stays to show what the terminal looks like afterwards.
        # fmt: off
        box.tmux(
            "-f", "/dev/null", "new-session", "-d", "-s", "screen",
            "-x", str(size[0]), "-y", str(size[1]), "-c", str(cwd or box.home),
            f"echo before; {command}; echo exit=$?; exec cat",
        )
        # fmt: on

    def text(self, *flags):
        return self.box.tmux("capture-pane", "-p", *flags, "-t", "screen")

    def see(self, *texts, timeout=6):
        eventually(
            lambda: all(text in self.text() for text in texts),
            timeout,
            f"{texts} not in\n{self.text()}",
        )
        return self.text()

    def gone(self, text, timeout=6):
        eventually(
            lambda: text not in self.text(), timeout, f"{text!r} still in\n{self.text()}"
        )

    def press(self, *keys):
        for key in keys:
            self.box.tmux("send-keys", "-t", "screen", key)
            time.sleep(0.03)

    def write(self, text):
        self.box.tmux("send-keys", "-t", "screen", "-l", text)

    def cursor(self):
        """The text of the option under the pointer."""
        lines = [line for line in self.text().splitlines() if line.startswith(" ❯")]
        return lines[-1][2:].strip() if lines else None

    def choose(self, label):
        """Move with the arrows to an option and press Enter."""
        for _ in range(40):
            if (self.cursor() or "").startswith(label):
                self.press("Enter")
                return
            before = self.cursor()
            self.press("Down")
            eventually(lambda: self.cursor() != before, 2, self.text())
        raise AssertionError(f"no option {label!r} in\n{self.text()}")

    def resize(self, columns, rows):
        self.box.tmux(
            "resize-window", "-t", "screen", "-x", str(columns), "-y", str(rows)
        )

    def pid(self):
        """Process of the panel, a child of the shell of the pane."""
        shell = self.box.tmux("display-message", "-p", "-t", "screen", "#{pane_pid}")
        children = Path(f"/proc/{shell}/task/{shell}/children").read_text().split()
        return int(children[0])
