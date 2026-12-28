"""Exercise the native stdio server through installed hosts."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import sys
import subprocess
import tempfile
import time

from harnesses import HARNESS_NAMES
from sandbox import RUST


SERVER = "latch_native"
TOOLS = {
    "latch_" + name
    for name in ("doctor", "run", "send", "expect", "output", "kill", "sessions")
}


# Prefix responses in the application so a PTY's local echo cannot pass the test.
PROGRAM = """\
import sys
from os import getpid
from pathlib import Path

with Path("pids").open("a") as pids:
    print(getpid(), file=pids)
for line in sys.stdin:
    print("receipt-" + line.rstrip("\\n"), flush=True)
"""

# Pi's installed coding-agent package uses this MCP runtime in both its built-in
# MCP extension and its CLI. The CLI has discovery but no tool-call command.
PI_CALLER = """\
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { createInterface } from "node:readline";

const [runtime, config, name] = process.argv.slice(2);
const { McpServerConnection, McpServerLog, createDefaultTransport } =
    await import(pathToFileURL(runtime));
const { loadMcpConfig } = await import(pathToFileURL(config));
const agentDir = process.env.PI_CODING_AGENT_DIR;
const cwd = process.cwd();
const { servers, errors } = loadMcpConfig({ agentDir, cwd, projectTrusted: false });
const entry = servers.find(server => server.name === name);
if (!entry || errors.length || !("command" in entry.config))
    throw new Error("Expected the disposable Pi stdio registration");

const connection = new McpServerConnection({
    entry, cwd, createTransport: createDefaultTransport,
    log: new McpServerLog(join(agentDir, "mcp-check.log")),
    onTools: () => {},
});
try {
    for await (const line of createInterface({ input: process.stdin })) {
        const { id, params: { tool, arguments: args } } = JSON.parse(line);
        const result = await connection.callTool(tool, args);
        console.log(JSON.stringify({ id, result }));
    }
} finally {
    await connection.close();
}
"""


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class JsonLines:
    """Drive a host's local request stream with bounded reads."""

    def __init__(self, proc):
        self.proc = proc
        self.pending = bytearray()
        self.number = 0
        self.approval_thread = None
        self.declined = 0

    def send(self, message):
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        self.proc.stdin.flush()

    def request(
        self, method, *, event_handler=None, allow_error=False, jsonrpc=False, **params
    ):
        self.number += 1
        msg = {"id": self.number, "method": method, "params": params}
        if jsonrpc:
            msg["jsonrpc"] = "2.0"
        self.send(msg)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            while (newline := self.pending.find(b"\n")) < 0:
                delay = max(0, deadline - time.monotonic())
                if not select.select([self.proc.stdout], [], [], delay)[0]:
                    raise RuntimeError(f"{method} timed out")
                chunk = os.read(self.proc.stdout.fileno(), 65536)
                require(chunk, f"Host closed stdout during {method}")
                self.pending.extend(chunk)
            event = json.loads(self.pending[:newline])
            del self.pending[: newline + 1]
            if "method" in event:
                if event_handler:
                    event_handler(event)
                elif "id" in event:
                    self.decline(event)
                continue
            if event.get("id") == self.number:
                if allow_error and "error" in event:
                    return {"error": event["error"]}
                require("result" in event, f"{method} failed: {event.get('error')}")
                return event["result"]
        raise RuntimeError(f"{method} timed out")

    def decline(self, event):
        params = event.get("params", {})
        require(
            self.approval_thread is not None
            and event["method"] == "mcpServer/elicitation/request"
            and params.get("threadId") == self.approval_thread
            and params.get("serverName") == SERVER
            and params.get("mode") == "form",
            f"Unexpected host request {event['method']}",
        )
        self.send(
            {
                "id": event["id"],
                "result": {"action": "decline", "content": None, "_meta": None},
            }
        )
        self.declined += 1


@contextmanager
def host_stream(command, workspace, env):
    with (
        tempfile.TemporaryFile() as stderr,
        subprocess.Popen(
            command,
            cwd=workspace,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
        ) as proc,
    ):
        try:
            try:
                yield JsonLines(proc)
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                    raise RuntimeError(
                        "Host did not shut down after stdin EOF"
                    ) from None
            require(proc.returncode == 0, f"Host exited with status {proc.returncode}")
        except Exception as exc:
            stderr.seek(0)
            log = stderr.read().decode(errors="replace").strip()
            if log:
                raise RuntimeError(f"{exc}\nHost stderr:\n{log[-3500:]}") from exc
            raise


def local(command, workspace, env):
    result = subprocess.run(
        command,
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    require(result.returncode == 0, (result.stdout + result.stderr).strip())
    return result.stdout.strip()


def program_pids(workspace):
    pids = workspace / "pids"
    return (
        [int(line) for line in pids.read_text().splitlines()] if pids.exists() else []
    )


def assert_reaped(pid):
    deadline = time.monotonic() + 5
    proc = Path("/proc") / str(pid)
    while proc.exists():
        require(time.monotonic() < deadline, f"PTY child {pid} was left behind")
        time.sleep(0.05)


def exercise(call, workspace, approval_error):
    def invoke(tool, *, error=None, **arguments):
        name = f"latch_{tool}"
        result = call(name, arguments)
        payload = result["structuredContent"]
        require(
            result.get("isError", False) == (error is not None),
            f"{name} returned unexpected status: {payload}",
        )
        content = result["content"]
        require(
            len(content) == 1
            and content[0]["type"] == "text"
            and json.loads(content[0]["text"]) == payload,
            f"{name} returned inconsistent MCP content",
        )
        if error is not None:
            require(payload.get("code") == error, f"{name} returned {payload}")
        return payload

    def listed():
        return {entry["session_id"] for entry in invoke("sessions")["sessions"]}

    def expect(session, marker):
        payload = invoke("expect", session_id=session, pattern=marker, timeout_ms=2000)
        require(marker in payload["output"], f"Missing application response {marker}")
        return payload["output"]

    invoke("doctor")
    require(not listed(), "The private connection began with sessions")
    invoke("run", program="unregistered", error="unknown_program")
    invoke("run", program="needs_approval", error=approval_error)
    require(
        not listed() and not program_pids(workspace), "Denied run started a process"
    )

    session = invoke("run", program="echo")["session_id"]
    require(listed() == {session}, "Started session is absent from the listing")
    invoke("send", session_id=session, text="forbidden!", error="input_denied")
    invoke("send", session_id=session, text="hello")
    matched = expect(session, "receipt-hello")
    output = invoke("output", session_id=session)["output"]
    require(
        "receipt-hello" not in output, "Output repeated an already consumed receipt"
    )
    require("forbidden!" not in matched + output, "Rejected input reached the PTY")
    (killed_pid,) = program_pids(workspace)
    invoke("kill", session_id=session)
    require(not listed(), "Killed session is still listed")
    assert_reaped(killed_pid)

    session = invoke("run", program="echo")["session_id"]
    invoke("send", session_id=session, text="disconnect")
    expect(session, "receipt-disconnect")
    _, live_pid = program_pids(workspace)
    require(Path(f"/proc/{live_pid}").exists(), "PTY child exited before disconnection")
    return live_pid


def codex_check(executable, workspace, env, register):
    register(Path(env["CODEX_HOME"]) / "config.toml")
    command = [executable, "app-server", "-c", "check_for_update_on_startup=false"]
    with host_stream(command, workspace, env) as rpc:
        rpc.request(
            "initialize",
            clientInfo={"name": "latch_native_probe", "version": "1.0"},
            capabilities={"experimentalApi": True, "requestAttestation": False},
        )
        rpc.send({"method": "initialized", "params": {}})
        thread = rpc.request("thread/start", cwd=str(workspace), ephemeral=True)
        thread_id = thread["thread"]["id"]
        discovered = rpc.request(
            "mcpServerStatus/list",
            threadId=thread_id,
            serverName=SERVER,
            detail="toolsAndAuthOnly",
        )["data"]
        (status,) = discovered
        require(
            status["name"] == SERVER and set(status["tools"]) == TOOLS,
            f"Unexpected Codex discovery: {status}",
        )

        def call(tool, arguments):
            interactive = arguments.get("program") == "needs_approval"
            if interactive:
                rpc.approval_thread = thread_id
            result = rpc.request(
                "mcpServer/tool/call",
                threadId=thread_id,
                server=SERVER,
                tool=tool,
                arguments=arguments,
            )
            if interactive:
                rpc.approval_thread = None
            return result

        pid = exercise(call, workspace, "approval_denied")
        require(rpc.declined == 1, "Codex did not forward the MCP approval form")
    assert_reaped(pid)
    return local([executable, "--version"], workspace, env)


def pi_runtime(executable, package):
    bin_path = Path(executable).resolve()
    if package is None:
        with bin_path.open("rb") as binary:
            header = binary.read(4096).decode(errors="replace")
        shim = re.search(r"^# cmd-shim-target=(.+)$", header, re.MULTILINE)
        cli = Path(shim[1]).resolve() if shim else bin_path
        package = next(
            (path for path in cli.parents if (path / "package.json").is_file()), None
        )
    require(package is not None, "Pass --pi-package for this Pi installation")
    runtime = package.resolve() / "dist/extensions/mcp/runtime.js"
    require(
        runtime.is_file(), f"Pi MCP runtime {runtime} is missing. Check --pi-package."
    )
    return runtime


def pi_check(executable, workspace, env, register, package):
    runtime = pi_runtime(executable, package)
    node = shutil.which("node", path=env["PATH"])
    require(node is not None, "Node.js is required by the installed Pi MCP runtime")
    register(Path(env["PI_CODING_AGENT_DIR"]) / "mcp.json")
    discovered = json.loads(
        local([executable, "mcp", "list", "--json"], workspace, env)
    )
    (status,) = discovered["servers"]
    require(
        not discovered["errors"]
        and status["name"] == SERVER
        and status["state"] == "connected"
        and set(status["tools"]) == TOOLS,
        f"Unexpected Pi discovery: {status}",
    )
    caller = workspace / "pi-caller.mjs"
    caller.write_text(PI_CALLER)
    command = [node, caller, runtime, runtime.with_name("config.js"), SERVER]
    with host_stream(command, workspace, env) as rpc:

        def call(tool, arguments):
            return rpc.request("call", tool=tool, arguments=arguments)

        pid = exercise(call, workspace, "approval_required")
    assert_reaped(pid)
    return f"Pi {local([executable, '--version'], workspace, env)}"


def isolated(host, executable, package):
    with tempfile.TemporaryDirectory(prefix="lrs-mcp-host-", dir="/tmp") as tmp:
        root = Path(tmp)
        home, temp, workspace = (root / name for name in ("home", "tmp", "work"))
        for directory in (home, temp, workspace):
            directory.mkdir(mode=0o700)
        (home / ".codex").mkdir(mode=0o700)
        config = root / "latch.json"
        fixture = {
            "argv": ["/usr/bin/python3", "-u", "-c", PROGRAM],
            "cwd": str(workspace),
        }
        config.write_text(
            json.dumps(
                {
                    "programs": {
                        "echo": {
                            **fixture,
                            "approval": "preapproved",
                            "input_pattern": "[a-z]{1,12}",
                        },
                        "needs_approval": fixture,
                    }
                }
            )
        )
        env = {
            "HOME": str(home),
            "TMPDIR": str(temp),
            "TMUX_TMPDIR": str(temp),
            "PATH": f"{Path(executable).parent}:/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "SHELL": "/bin/bash",
            "TERM": "dumb",
            "NO_COLOR": "1",
            "CODEX_HOME": str(home / ".codex"),
            "PI_CODING_AGENT_DIR": str(home / ".pi/agent"),
            "PI_OFFLINE": "1",
        }
        env.update(
            {
                "XDG_CONFIG_HOME": str(home / ".config"),
                "XDG_CACHE_HOME": str(home / ".cache"),
                "XDG_DATA_HOME": str(home / ".local/share"),
                "XDG_STATE_HOME": str(home / ".local/state"),
            }
        )
        log = root / "observed.jsonl"
        relay = root / "observe"
        observer = Path(__file__).with_name("mcp_observer.py").resolve()
        relay.write_text(
            "#!/bin/sh\nexec "
            + shlex.join([sys.executable, "-B", str(observer), str(log), str(RUST)])
            + ' "$@"\n'
        )
        relay.chmod(0o700)
        profiles = []

        def register(path):
            path = Path(path)
            require(path.resolve().is_relative_to(root), "Profile escaped the pilot")
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            before = path.read_bytes() if path.exists() else None
            cmd = [
                RUST,
                "--json",
                "mcp-setup",
                host,
                "--file",
                path,
                "--config",
                config,
                "--binary",
                relay,
                "--apply",
            ]
            reply = json.loads(local(cmd, workspace, env))
            require(reply["status"] == "applied", "Expected a new registration")
            profiles.append((path, before, path.read_bytes()))
            return path

        if host in ("codex", "pi"):
            version = (
                codex_check(executable, workspace, env, register)
                if host == "codex"
                else pi_check(executable, workspace, env, register, package)
            )
            result = {
                "version": version,
                "evidence": "calls",
                "detail": "All seven tools, permission checks and disconnect cleanup passed.",
            }
        else:
            if host in ("lumo", "agy"):
                from mcp_lumo_agy import check
            elif host in ("claude", "kimi", "goose"):
                from mcp_claude_kimi_goose import check
            else:
                from mcp_kilo_opencode_cline import check
            result = check(host, executable, workspace, env, config, register)
        require(profiles, "Host check skipped the generated configuration")
        events = (
            [json.loads(line) for line in log.read_text().splitlines()]
            if log.exists()
            else []
        )
        protocols = sorted({e["protocol"] for e in events if "protocol" in e})
        discovery = any(e.get("tools") == sorted(TOOLS) for e in events)
        calls = sum(1 for e in events if e.get("call"))
        if result["evidence"] in ("discovery", "calls"):
            require(discovery, "Missing observed seven-tool list")
        if result["evidence"] == "calls":
            require(calls >= 7, "Expected native tool responses")
        elif discovery:
            result["evidence"] = "discovery"
        elif protocols:
            result["evidence"] = "handshake"
        result.update(protocols=protocols, discovery=discovery, tool_responses=calls)
        result["removal"] = "restored"
        for path, before, installed in profiles:
            command = [RUST, "--json", "mcp-setup", host, "--file", path, "--remove"]
            if path.exists() and path.read_bytes() != installed:
                # Some clients rewrite their own settings when starting up.
                edited = path.read_bytes()
                refused = subprocess.run(
                    command,
                    env=env,
                    cwd=workspace,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=10,
                )
                require(
                    refused.returncode == 1 and path.read_bytes() == edited,
                    "An external host edit was not preserved",
                )
                result["removal"] = "external_edit"
            else:
                require(
                    json.loads(local(command, workspace, env))["status"] == "removed",
                    "Failed to remove the registration",
                )
                require(
                    (path.read_bytes() if path.exists() else None) == before,
                    "Profile was not restored exactly",
                )
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=HARNESS_NAMES, action="append")
    parser.add_argument(
        "--pi-package", type=Path, help="installed Pi coding-agent package directory"
    )
    options = parser.parse_args()
    if not os.access(RUST, os.X_OK):
        parser.error(
            f"Build the release binary or set LATCH_PILOT_BINARY. Expected {RUST}"
        )
    failed = False
    for host in dict.fromkeys(options.host or HARNESS_NAMES):
        try:
            executable = shutil.which(host)
            require(executable is not None, f"{host} executable is required")
            result = isolated(host, executable, options.pi_package)
            print(json.dumps({"host": host, **result}), flush=True)
            if result["removal"] != "restored" or not result["discovery"]:
                failed = True
        except (
            KeyError,
            TypeError,
            ValueError,
            RuntimeError,
            OSError,
            subprocess.SubprocessError,
        ) as exc:
            print(json.dumps({"host": host, "error": str(exc)}))
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
