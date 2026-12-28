"""Check the Codex sandbox locally, or explicitly run one model-backed MCP trial."""

import argparse
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import time

from adoption import environment, evaluate, trial

TASK = """Use only the six latch_trial MCP tools to solve this synthetic challenge.
Do not use shell commands, files or other servers. In order, call latch_doctor,
latch_run, latch_send with the actual session_id and eight hex digits from
CHALLENGE, latch_expect, latch_kill, then latch_sessions. Use the same ID.
Wait for each tool to finish. If the list is empty reply with only the exact
RECEIPT- value from latch_expect. If any tool is unavailable report failure."""


def check_shell(codex, project):
    """Compare the same private adapter before, inside and after the sandbox."""
    temp = project.parent / "codex-tmp"
    temp.mkdir(mode=0o700)
    env = dict(environment(project.parent), TMPDIR=str(temp))
    adapter = project / ".latch-agents/codex"
    sandbox = [codex, "sandbox", "-P", ":workspace", "--"]

    def call(command, *, restricted=False):
        invocation = [*sandbox, adapter, command] if restricted else [adapter, command]
        result = subprocess.run(
            invocation, env=env, cwd=project, capture_output=True, timeout=20
        )
        try:
            data = json.loads(result.stdout)
        except ValueError:
            data = {}
        return result.returncode, data if isinstance(data, dict) else {}

    before, first = call("doctor")
    status, inside = call("doctor", restricted=True)
    listing, sessions = call("sessions", restricted=True)
    after, last = call("doctor")
    if (
        before
        or after
        or first != last
        or not first.get("running")
        or first.get("daemon") != "rust"
        or not first.get("socket")
        or first["socket"] != inside.get("socket")
    ):
        return "invalid_control"
    if (
        status == listing == 0
        and inside.get("ready")
        and sessions.get("sessions") == []
    ):
        return "available"
    if (
        status == listing == 1
        and inside.get("code") == "unavailable"
        and sessions.get("code") == "transport"
        and "os error 1)" in sessions.get("message", "")
    ):
        return "socket_permission_denied"
    return "inconclusive"


def conversation(proc, cwd):
    """Drive one ephemeral turn. Only the operator may approve a trial tool."""

    def send(message):
        proc.stdin.write((json.dumps(message) + "\n").encode())
        proc.stdin.flush()

    def request(number, method, **params):
        send({"id": number, "method": method, "params": params})

    deadline = time.monotonic() + 240
    request(1, "initialize", clientInfo={"name": "latch_trial", "version": "1.0"})
    thread = None
    answer = None
    while select.select([proc.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
        line = proc.stdout.readline()
        if not line:
            return None
        event = json.loads(line)
        rid, method = event.get("id"), event.get("method")
        data = event.get("params") or {}
        if rid is not None and method:
            if (
                method != "mcpServer/elicitation/request"
                or data.get("serverName") != "latch_trial"
                or not thread
                or data.get("threadId") != thread
                or data.get("mode") == "url"
            ):
                print("Unexpected request. Ending trial.", file=sys.stderr)
                return None
            print("Latch trial approval", json.dumps(data["message"]), file=sys.stderr)
            if not sys.stdin.isatty():
                return None
            allow = (
                input("Approve this single tool call? [y/N] ").strip().lower() == "y"
            )
            send(
                {
                    "id": rid,
                    "result": {
                        "action": "accept" if allow else "decline",
                        "content": None,
                        "_meta": None,
                    },
                }
            )
            if not allow:
                return None
        elif "error" in event:
            return None
        elif rid == 1:
            send({"method": "initialized", "params": {}})
            request(
                2, "thread/start", cwd=cwd, ephemeral=True, sandbox="workspace-write"
            )
        elif rid == 2:
            thread = event["result"]["thread"]["id"]
            request(
                3, "turn/start", threadId=thread, input=[{"type": "text", "text": TASK}]
            )
        elif thread and data.get("threadId") == thread:
            if method == "item/completed":
                item = data["item"]
                if (
                    item["type"] == "agentMessage"
                    and item.get("phase") == "final_answer"
                ):
                    answer = item["text"]
            elif method == "turn/completed":
                return answer if data["turn"]["status"] == "completed" else None
    return None


def run_mcp(codex, project):
    """Register only for this invocation. Keep the model workspace separate."""
    script = Path(__file__).resolve().with_name("challenge_mcp.py")
    args = ["-B", str(script), str(project)]
    with tempfile.TemporaryDirectory(prefix="lc-", dir="/tmp") as cwd:
        command = [
            codex,
            "app-server",
            "-c",
            f"mcp_servers.latch_trial.command={json.dumps(sys.executable)}",
            "-c",
            f"mcp_servers.latch_trial.args={json.dumps(args)}",
            "-c",
            "mcp_servers.latch_trial.required=true",
        ]
        env = {
            k: os.environ[k]
            for k in ("HOME", "LANG", "PATH", "SHELL", "USER", "LOGNAME")
            if k in os.environ
        }
        env.update(TMPDIR=cwd, TERM="dumb", NO_COLOR="1")
        with subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        ) as proc:
            try:
                answer = conversation(proc, cwd)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if answer is None:
            return "incomplete_turn"
        return evaluate(project, answer)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "package", type=Path, help="trusted extracted distribution directory"
    )
    parser.add_argument(
        "--live-mcp",
        action="store_true",
        help="send one synthetic task to the configured Codex provider",
    )
    options = parser.parse_args()
    codex = shutil.which("codex")
    if not codex:
        parser.error("Codex CLI required")
    if options.live_mcp and not sys.stdin.isatty():
        parser.error("--live-mcp needs an interactive terminal for operator approval")
    with trial("codex", options.package) as project:
        if options.live_mcp:
            result = run_mcp(codex, project)
        else:
            result = check_shell(codex, project)
    print(
        json.dumps(
            {"transport": "mcp" if options.live_mcp else "shell", "result": result}
        )
    )
    return 0 if result in ("available", "passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
