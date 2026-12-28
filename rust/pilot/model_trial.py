"""Opt-in model turn against a temporary native Latch MCP registration on Linux."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from adoption import CHALLENGE
from agent_result import _receipt
from harnesses import HARNESS_NAMES
from live_cline_acp import valid_arguments
from observe import environment
from sandbox import RUST

ORDER = ("doctor", "run", "expect", "send", "expect", "output", "kill", "sessions")
TASK = """Use only the latch_native MCP tools for this synthetic PTY exercise.
No shell, files, other servers or delegation. Make exactly eight calls in
this order, waiting for each result. Keep the same session_id from step 2.
1. latch_doctor
2. latch_run with program "challenge"
3. latch_expect with pattern "CHALLENGE [0-9a-f]{8}"
4. latch_send with text "confirm DIGITS" replacing DIGITS with the eight
actual hex digits from step 3. Enter is automatic.
5. latch_expect with pattern "RECEIPT-[0-9a-f]{16}"
6. latch_output to check the buffer is drained
7. latch_kill to close the same session
8. latch_sessions to check the list is empty
If a tool is unavailable or denied stop and report failure. Otherwise reply
with only the exact RECEIPT- value from step 5, including all 16 hex digits."""


def verify(events, answer):
    """Match calls and replies within one observed native server process."""
    if len(events) != 1 + 2 * len(ORDER) or events[0] != ["connected"]:
        return False
    results = []
    args = []
    for i, name in enumerate(ORDER):
        call, reply = events[1 + 2 * i : 3 + 2 * i]
        if (
            len(call) != 4
            or call[0] != "call"
            or call[2] != "latch_" + name
            or len(reply) != 3
            or reply[:2] != ["result", call[1]]
            or not valid_arguments(name, i, call[3])
            or not isinstance(reply[2], dict)
            or "code" in reply[2]
        ):
            return False
        args.append(call[3])
        results.append(reply[2])
    sid = results[1].get("session_id")
    if not isinstance(sid, str) or not re.fullmatch("[0-9a-f]{32}", sid):
        return False
    try:
        pin = re.fullmatch(r"CHALLENGE ([0-9a-f]{8})", results[2]["output"].strip())
        if not pin:
            return False
        text = "confirm " + pin[1]
        output = results[4]["output"].splitlines()
        return (
            results[0]["programs"] == ["challenge"]
            and all(a.get("session_id") == sid for a in args[2:7])
            and all(r.get("session_id") == sid for r in results[1:7])
            and args[3]["text"] == text
            and output in ([answer], [text, answer])
            and _receipt(answer) == answer
            and results[5]["output"] == ""
            and results[7]["sessions"] == []
        )
    except (KeyError, AttributeError, ValueError):
        return False


def codex(t):
    import tomllib

    t.mount(".codex/auth.json")
    path = Path.home() / ".codex/config.toml"
    settings = tomllib.loads(path.read_text()) if path.exists() else {}
    if settings.get("model_provider", "openai") != "openai" or settings.get("profile"):
        raise ValueError("Unsupported provider profile")
    profile = t.home / ".codex/config.toml"
    profile.parent.mkdir(exist_ok=True)
    profile.write_text(
        "".join(
            f"{k} = {json.dumps(settings[k])}\n"
            for k in ("model", "model_reasoning_effort")
            if k in settings
        )
    )
    t.register(profile)
    # This entire profile is disposable. Scope client permission to the
    # seven challenge tools and retain the read-only shell sandbox.
    with profile.open("a") as out:
        for name in sorted(set(ORDER)):
            print(
                f'\n[mcp_servers.latch_native.tools.latch_{name}]\napproval_mode = "approve"',
                file=out,
            )
    t.env["CODEX_HOME"] = str(profile.parent)
    return [
        t.exe,
        "exec",
        "--sandbox",
        "read-only",
        "--ephemeral",
        "--skip-git-repo-check",
        "--color",
        "never",
        t.task,
    ]


class Trial:
    task = TASK

    def __init__(self, host, root, exe):
        self.host, self.root, self.exe = host, root, exe
        self.work = root / "work"
        self.home = root / "home"
        self.logs = root / "logs"
        for directory in (self.work, self.home, self.logs, root / "tmp"):
            directory.mkdir(mode=0o700)
        self.env = dict(
            environment(self.home),
            PATH=f"{exe.parent}:/usr/local/bin:/usr/bin:/bin",
            TMPDIR=str(root / "tmp"),
            TMUX_TMPDIR=str(root / "tmp"),
            TERM="dumb",
            NO_COLOR="1",
        )
        self.env.update(
            XDG_CONFIG_HOME=str(self.home / ".config"),
            XDG_DATA_HOME=str(self.home / ".local/share"),
            XDG_STATE_HOME=str(self.home / ".local/state"),
            XDG_CACHE_HOME=str(self.home / ".cache"),
        )
        self.kimi_refresh = False
        self.mounts = []
        self.registered = False
        self.policy = root / "policy.json"
        self.policy.write_text(
            json.dumps(
                {
                    "programs": {
                        "challenge": {
                            "argv": ["/usr/bin/python3", "-I", "-u", "-c", CHALLENGE],
                            "cwd": str(root),
                            "approval": "preapproved",
                            "input_pattern": "confirm [0-9a-f]{8}",
                        }
                    }
                }
            )
        )
        shutil.copyfile(RUST, root / "latch-rs")
        (root / "latch-rs").chmod(0o500)
        shutil.copyfile(Path(__file__).with_name("model_relay.py"), root / "relay")
        (root / "relay").chmod(0o500)

    def mount(self, relative):
        src = Path.home() / relative
        dest = self.home / relative
        if not dest.resolve().is_relative_to(self.home):
            raise ValueError("Invalid mount")
        if src.exists():
            mode = "--ro-bind"
            if (
                self.host == "kimi"
                and self.kimi_refresh
                and relative == ".kimi-code/credentials"
            ):
                # Only Kimi's own OAuth store needs normal refresh writes.
                if src.resolve() != src or not src.is_dir():
                    raise ValueError("Unexpected Kimi store")
                mode = "--bind"
            self.mounts.extend([mode, src, dest])

    def inherit(self, *names):
        self.env.update({k: os.environ[k] for k in names if k in os.environ})

    def register(self, path):
        path = Path(path)
        if self.registered or not any(
            path.resolve().is_relative_to(d) for d in (self.home, self.work)
        ):
            raise ValueError("Invalid registration")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        subprocess.run(
            [
                RUST,
                "--json",
                "mcp-setup",
                self.host,
                "--file",
                path,
                "--config",
                self.policy,
                "--binary",
                self.root / "relay",
                "--apply",
            ],
            env=environment(self.root),
            cwd=self.work,
            capture_output=True,
            check=True,
            timeout=10,
        )
        self.registered = True
        return path

    def sandbox(self, command):
        if not self.registered:
            raise ValueError("No registration")
        args = [
            "/usr/bin/bwrap",
            "--unshare-all",
            "--share-net",
            "--die-with-parent",
            "--new-session",
            "--ro-bind",
            "/usr",
            "/usr",
            "--symlink",
            "usr/bin",
            "/bin",
            "--symlink",
            "usr/lib",
            "/lib",
            "--symlink",
            "usr/lib64",
            "/lib64",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            "/tmp",
            "--tmpfs",
            "/home",
            "--dir",
            "/run",
            "--dir",
            "/var",
            "--symlink",
            "/tmp",
            "/var/tmp",
            "--ro-bind",
            self.root,
            self.root,
        ]
        for directory in (self.home, self.work, self.logs, self.root / "tmp"):
            args.extend(["--bind", directory, directory])
        for item in "passwd group nsswitch.conf hosts resolv.conf ssl/certs localtime os-release ld.so.cache gai.conf services".split():
            path = Path("/etc") / item
            args.extend(["--ro-bind-try", path.resolve(), path])
        pnpm = Path.home() / ".local/share/pnpm"
        if self.exe.is_relative_to(pnpm):
            args.extend(["--ro-bind", pnpm, pnpm])
        elif not self.exe.is_relative_to("/usr"):
            args.extend(["--ro-bind", self.exe.resolve(), self.exe])
        return [*args, *self.mounts, "--chdir", self.work, "--", *command]


def cline_acp(t):
    from live_kilo_opencode_cline import configure

    configure(t)
    script = t.root / "cline_acp.py"
    shutil.copyfile(Path(__file__).with_name("live_cline_acp.py"), script)
    return [
        "/usr/bin/python3",
        "-I",
        script,
        t.exe,
        t.home / ".cline/data",
        t.task,
        *ORDER,
    ]


def adapter(host, acp=False):
    if acp and host == "cline":
        return cline_acp, lambda host, stdout: stdout.strip()
    if host == "codex":
        return codex, lambda host, stdout: stdout.strip()
    if host in ("claude", "kimi", "goose"):
        import live_claude_kimi_goose as client
    elif host in ("kilo", "opencode", "cline"):
        import live_kilo_opencode_cline as client
    else:
        import live_pi_lumo_agy as client
    return client.configure, client.answer


def read_traffic(logs):
    """Keep observed counts after interruption but never verify damaged logs."""
    report = {"connected": False, "calls": 0}
    active = []
    sizes = {"connected": 1, "call": 4, "result": 3}
    try:
        for path in logs.iterdir():
            events = []
            with path.open("rb") as stream:
                for line in stream:
                    event = json.loads(line)
                    if (
                        not isinstance(event, list)
                        or not event
                        or not isinstance(event[0], str)
                        or sizes.get(event[0]) != len(event)
                    ):
                        return report, None
                    events.append(event)
                    if event[0] == "connected":
                        report["connected"] = True
                    elif event[0] == "call":
                        report["calls"] += 1
            if any(e[0] == "call" for e in events):
                active.append(events)
    except (OSError, ValueError, RecursionError):
        return report, None
    return report, active[0] if len(active) == 1 else None


def run(t, configure, answer, timeout=150):
    command = t.sandbox(configure(t))
    try:
        proc = subprocess.run(
            command,
            cwd=t.work,
            env=t.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        proc = None
    report, events = read_traffic(t.logs)
    if proc is None:
        status = "timeout"
    elif proc.returncode:
        status = "client_error"
    else:
        try:
            reply = answer(t.host, proc.stdout.decode()).strip()
        except (ValueError, TypeError, KeyError, IndexError):
            reply = None
        status = "passed" if events and verify(events, reply) else "incomplete"
    return {**report, "result": status}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("host", choices=HARNESS_NAMES)
    parser.add_argument(
        "--live",
        action="store_true",
        required=True,
        help="Allow one real provider turn (may consume quota)",
    )
    parser.add_argument(
        "--kimi-refresh",
        action="store_true",
        help="Let Kimi persist its usual provider refresh in the existing credential directory",
    )
    parser.add_argument(
        "--cline-acp",
        action="store_true",
        help="Use Cline ACP with one-time permissions for the eight trial calls",
    )
    args = parser.parse_args()
    if args.cline_acp and args.host != "cline":
        parser.error("--cline-acp only applies to Cline")
    if args.kimi_refresh and args.host != "kimi":
        parser.error("--kimi-refresh only applies to Kimi")
    start = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="lmt-", dir="/tmp") as tmp:
            exe = shutil.which(args.host)
            if not exe:
                raise FileNotFoundError()
            trial = Trial(args.host, Path(tmp), Path(exe))
            trial.kimi_refresh = args.kimi_refresh
            report = run(trial, *adapter(args.host, args.cline_acp))
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError):
        report = {"result": "setup_error"}
    print(
        json.dumps(
            {
                "host": args.host,
                "mode": "acp" if args.cline_acp else "cli",
                "kimi_refresh": args.kimi_refresh,
                **report,
                "seconds": round(time.monotonic() - start, 1),
            }
        )
    )
    return int(report["result"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
