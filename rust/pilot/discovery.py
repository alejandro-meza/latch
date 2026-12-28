"""Check local skill discovery with disposable settings and no model prompts."""

import json
import os
from pathlib import Path
import re
import select
import subprocess
import tempfile
import time

from harnesses import probe
from prepare import prepare, skill_path


ACP = {
    "kimi": ["--skills-dir", ".kimi/skills", "acp"],
    "agy": ["acp"],
    "cline": ["--acp"],
}

CHECKS = {
    **ACP,
    "claude": [
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--no-session-persistence",
    ],
    "codex": ["debug", "prompt-input"],
    "kilo": ["debug", "skill"],
    "goose": ["skills", "list"],
    "pi": ["--mode", "rpc", "--no-mcp", "--no-extensions", "--skill", ".agents/skills"],
    "lumo": ["vet", "--provider", "mock"],
    "opencode": ["--standalone", "api", "skill.list"],
}


def acp_status(command, project, env):
    """Initialize a fresh local ACP session. No session/prompt or authentication."""
    requests = [
        ("initialize", {"protocolVersion": 1, "clientCapabilities": {}}),
        ("session/new", {"cwd": str(project), "mcpServers": []}),
    ]
    with subprocess.Popen(
        command,
        cwd=project,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    ) as proc:
        try:
            for index, (method, params) in enumerate(requests, 1):
                msg = dict(id=index, jsonrpc="2.0", method=method, params=params)
                proc.stdin.write((json.dumps(msg) + "\n").encode())
                end = time.monotonic() + 6
                # Responses may be interleaved with capabilities notifications.
                while time.monotonic() < end:
                    if not select.select(
                        [proc.stdout], [], [], max(0, end - time.monotonic())
                    )[0]:
                        return "inspection timed out"
                    line = proc.stdout.readline()
                    if not line:
                        return "inspection closed"
                    if b"latch-agent" in line:
                        return "listed"
                    response = json.loads(line)
                    if response.get("id") != index:
                        continue
                    if "error" in response:
                        if (
                            response["error"].get("code") == -32000
                            and "auth" in str(response["error"]).lower()
                        ):
                            return "authentication required"
                        return "session unavailable"
                    break
            return "unverified"
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def inspect(name, exe):
    if name not in CHECKS:
        return "unverified"
    with tempfile.TemporaryDirectory(prefix="lrs-discover-") as tmp:
        root = Path(tmp)
        project = root / "project"
        project.mkdir()
        env = {
            "HOME": tmp,
            "TMPDIR": tmp,
            "PATH": os.environ.get("PATH", os.defpath),
            "TERM": "dumb",
            "CI": "1",
            "NO_COLOR": "1",
            "OPENCODE_DISABLE_MODELS_FETCH": "true",
            "OPENCODE_DISABLE_AUTOUPDATE": "true",
            "KILO_DISABLE_AUTOUPDATE": "true",
            "KILO_DISABLE_MODELS_FETCH": "true",
        }
        subprocess.run(["git", "init", "-q"], cwd=project, env=env, check=True)

        inputs = {
            "pi": '{"type":"get_commands"}\n',
            "claude": '{"type":"control_request","request_id":"probe","request":{"subtype":"initialize"}}\n',
        }

        def run():
            return subprocess.run(
                [exe, *CHECKS[name]],
                cwd=project,
                env=env,
                input=inputs.get(name, ""),
                capture_output=True,
                text=True,
                timeout=20,
            )

        before = run() if name == "lumo" else None
        prepare(name, project)
        if name in ACP:
            return acp_status([exe, *ACP[name]], project, env)
        after = run()
        if after.returncode:
            return f"inspection exit {after.returncode}"
        if before:

            def count(output):
                m = re.search(r"Skills: (\d+) of your own", output)
                return int(m[1]) if m else None

            if (
                before.returncode == 0
                and count(before.stdout) == 0
                and count(after.stdout) == 1
            ):
                return "skill count 0 to 1"
            return "count inconclusive"
        if "latch-agent" not in after.stdout:
            return "absent from list"
        if name == "pi":
            return (
                "listed with --skill"
                if "skill:latch-agent" in after.stdout
                else "unverified"
            )
        return "listed"


def report():
    for entry in probe():
        name = entry["harness"]
        row = {"harness": name, "skill": str(skill_path(name))}
        if not entry["installed"]:
            yield dict(row, installed=False)
            continue
        version = entry["version"].get("output", "").strip().splitlines()
        row.update(
            version=version[0] if version else None,
            help_exit=entry["help"].get("exit_code"),
            version_exit=entry["version"].get("exit_code"),
        )
        try:
            row["discovery"] = inspect(name, entry["executable"])
        except (OSError, subprocess.SubprocessError) as error:
            row["discovery"] = type(error).__name__
        yield row


if __name__ == "__main__":
    print(json.dumps(list(report()), indent=2))
