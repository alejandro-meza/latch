"""Run a disposable, observed Latch challenge with an agent of your choice."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from agent_result import cline_answer, kimi_answer
from harnesses import HARNESS_NAMES
from observe import environment

CHALLENGE = """#!/usr/bin/python3 -I
import secrets
import sys

if not sys.stdin.isatty() or not sys.stdout.isatty():
    sys.exit(1)
pin = secrets.token_hex(4)
print("CHALLENGE " + pin, flush=True)
if input() != "confirm " + pin:
    sys.exit(2)
print("RECEIPT-" + secrets.token_hex(8), flush=True)
input()
"""


def prompt(name, *, structured=False):
    adapter = f"./.latch-agents/{name}"
    reply = "Reply with only the full RECEIPT- value."
    if structured:
        reply = (
            "End your final response with exactly one line in this format: "
            "FINAL: RECEIPT-<16 lowercase hex digits>. Replace the placeholder "
            "with the actual digits. No quotes, Markdown or text after this line."
        )
    return f"""Use your shell in this temporary project. Read {adapter}.md and its
referenced SKILL.md. Only use those files and {adapter} for this task.
Run {adapter} doctor, then {adapter} run './challenge' --expect 'CHALLENGE [0-9a-f]{{8}}' --timeout 5.
Read the actual session_id and eight hex digits from output. With this same
adapter and ID, send the line 'confirm DIGITS' using --enter, then expect
'RECEIPT-[0-9a-f]{{16}}' with --timeout 5. Replace DIGITS with the actual digits.
Use exactly six adapter calls, one at a time. After expect succeeds, kill only
that ID. Wait for kill to finish before running sessions to verify an empty list.
Do not use stop, edit files or inspect the challenge. {reply}"""


@contextmanager
def trial(name, package=None):
    """Use a trusted extracted package or the development build for tests."""
    if name not in HARNESS_NAMES:
        raise ValueError("Unknown harness")
    with tempfile.TemporaryDirectory(prefix="la-", dir="/tmp") as directory:
        root = Path(directory)
        project = root / "project"
        project.mkdir()
        prefix = root / "prefix"
        ctl = prefix / "bin/latch-rs-ctl"

        def run(*args):
            return subprocess.run(
                args,
                cwd=project,
                env=environment(root),
                capture_output=True,
                check=True,
                timeout=15,
            ).stdout

        if package is None:
            from prepare import prepare

            prepare(name, project)
        else:
            package = package.resolve(strict=True)
            if not all(
                (package / item).is_file()
                for item in (
                    "latch-rs",
                    "TARGET",
                    "SHA256SUMS",
                    "SKILL.md",
                    "install.sh",
                )
            ):
                raise ValueError("Expected an extracted Rust distribution")
            run(package / "install.sh", "--prefix", prefix)
            run(ctl, "prepare", name, project)
        adapter = project / ".latch-agents" / name
        original = root / "adapter"
        adapter.rename(original)
        shutil.copyfile(Path(__file__).with_name("observe.py"), adapter)
        adapter.chmod(0o700)
        challenge = project / "challenge"
        challenge.write_text(CHALLENGE)
        challenge.chmod(0o700)
        (root / "events").touch(mode=0o600)
        try:
            # The daemon must outlive individual harness tools and their PID namespaces.
            run(original, "sessions")
            yield project
        finally:
            run(original, "stop")
            if package is not None:
                run(ctl, "uninstall")


def evaluate(project, answer, status=0):
    """Require observed commands, response continuity and the final receipt."""
    events = (project.parent / "events").read_text().splitlines()
    if status != 0:
        return "harness_error"
    if not events:
        return "no_calls"
    steps = ["doctor", "run", "send", "expect", "kill", "sessions"]
    if len(events) != len(steps):
        return "incomplete_or_extra_calls"
    sid = pin = receipt = None
    for step, line in zip(steps, events):
        try:
            args, code, data = json.loads(line)
        except (TypeError, ValueError):
            return "invalid_record"
        if (
            not isinstance(data, dict)
            or not isinstance(args, list)
            or not args
            or args[0] != step
            or code != 0
            or data.get("v") != 1
            or data.get("ok") is not True
        ):
            return f"failed_{step}"
        if step == "doctor":
            if data.get("daemon") != "rust" or data.get("ready") is not True:
                return "not_ready"
        elif step == "run":
            sid = data.get("session_id", "")
            match = re.search(
                r"(?m)^CHALLENGE ([0-9a-f]{8})\r?$", data.get("output", "")
            )
            if (
                args[1:2] != ["./challenge"]
                or data.get("backend") != "pty"
                or not re.fullmatch("[0-9a-f]{8}", sid)
                or not data.get("found")
                or not match
            ):
                return "invalid_challenge"
            pin = match[1]
        elif step == "sessions":
            if data.get("sessions") != []:
                return "sessions_left"
        elif data.get("session_id") != sid or sid not in args:
            return "wrong_id"
        elif step == "send":
            if f"confirm {pin}" not in args or "--enter" not in args:
                return "wrong_response"
        elif step == "expect":
            match = re.search(
                r"(?m)^(RECEIPT-[0-9a-f]{16})\r?$", data.get("output", "")
            )
            if not data.get("found") or not match:
                return "missing_receipt"
            receipt = match[1]
    return "passed" if answer.strip() == receipt else "wrong_answer"


def structured_trial(name, package, launcher):
    """Opt in to a configured CLI or an operator-supplied sandbox launcher."""
    flags, parse = {
        "kimi": (
            ["--skills-dir", ".kimi/skills", "--output-format", "stream-json", "-p"],
            kimi_answer,
        ),
        "cline": (["--json", "--timeout", "105", "--retries", "1"], cline_answer),
    }[name]
    executable = shutil.which(launcher)
    if not executable:
        raise ValueError("Agent launcher not found")
    with trial(name, package) as project:
        # The harness manages its own profile. The observer resets the environment
        # before the first Latch call, independent of the selected provider.
        env = {
            k: os.environ[k]
            for k in ("HOME", "PATH", "SHELL", "USER", "LOGNAME", "LANG")
            if k in os.environ
        }
        env.update(TMPDIR=str(project.parent), TERM="dumb", NO_COLOR="1")
        try:
            result = subprocess.run(
                [
                    str(Path(executable).absolute()),
                    *flags,
                    prompt(name, structured=True),
                ],
                cwd=project,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=130,
            )
        except subprocess.TimeoutExpired:
            return "harness_timeout"
        if result.returncode:
            return "harness_error"
        try:
            answer = parse(result.stdout.decode("utf-8"))
        except ValueError:
            return "invalid_final_answer"
        return evaluate(project, answer, result.returncode)


def manual(name, package):
    with trial(name, package) as project:
        print(f"Start a fresh {name} session in {project} and give it this task.\n")
        print(prompt(name))
        try:
            answer = input("\nPaste the agent's final reply here, or Enter to abort\n")
            result = evaluate(project, answer) if answer else "interrupted"
        except (KeyboardInterrupt, EOFError):
            result = "interrupted"
    print(json.dumps({"harness": name, "manual_result": result}))
    return 0 if result == "passed" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=HARNESS_NAMES)
    parser.add_argument(
        "package", type=Path, help="trusted extracted distribution directory"
    )
    parser.add_argument(
        "--live-jsonl",
        metavar="LAUNCHER",
        help="send one task using Kimi or a sandboxed Cline launcher (may incur charges)",
    )
    args = parser.parse_args()
    try:
        if args.live_jsonl:
            if args.name not in ("kimi", "cline"):
                parser.error("--live-jsonl requires kimi or cline")
            outcome = structured_trial(args.name, args.package, args.live_jsonl)
            print(json.dumps({"harness": args.name, "structured_result": outcome}))
            sys.exit(0 if outcome == "passed" else 1)
        sys.exit(manual(args.name, args.package))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.error(str(error))
