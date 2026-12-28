"""One synthetic Latch exercise over MCP stdio. No general command execution."""

import json
from pathlib import Path
import re
import subprocess
import sys

from observe import environment

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
HEX = {"type": "string", "pattern": "^[0-9a-f]{8}$"}
ID = {"session_id": HEX}
STEPS = {
    "doctor": ("Check the private Rust daemon.", {}),
    "run": ("Start the fixed PTY challenge. Read its ID and eight hex digits.", {}),
    "send": ("Confirm the digits printed by the challenge.", {**ID, "digits": HEX}),
    "expect": ("Read the receipt.", ID),
    "kill": ("Remove this challenge session.", ID),
    "sessions": ("Verify that no sessions remain.", {}),
}
TOOLS = [
    {
        "name": f"latch_{step}",
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": fields,
            "required": list(fields),
            "additionalProperties": False,
        },
    }
    for step, (description, fields) in STEPS.items()
]


def tool_result(data, error=False):
    return {
        "content": [{"type": "text", "text": json.dumps(data)}],
        "isError": error,
    }


class Challenge:
    def __init__(self, project):
        self.project = project
        self.index = 0
        self.sid = None
        self.started = False
        self.ready = False

    def call(self, name, args):
        if self.index >= len(TOOLS) or name != TOOLS[self.index]["name"]:
            return tool_result("Unexpected step", True)
        fields = TOOLS[self.index]["inputSchema"]["properties"]
        if (
            not isinstance(args, dict)
            or args.keys() != fields.keys()
            or any(
                not isinstance(v, str) or not re.fullmatch("[0-9a-f]{8}", v)
                for v in args.values()
            )
            or args.get("session_id") != (self.sid if "session_id" in fields else None)
        ):
            return tool_result("Invalid challenge arguments", True)

        step = name.removeprefix("latch_")
        command = [self.project / ".latch-agents/codex", step]
        if step == "run":
            command.extend(
                ["./challenge", "--expect", "CHALLENGE [0-9a-f]{8}", "--timeout", "5"]
            )
        if "session_id" in fields:
            command.append(self.sid)
        if step == "send":
            command.extend([f"confirm {args['digits']}", "--enter"])
        if step == "expect":
            command.extend(["RECEIPT-[0-9a-f]{16}", "--timeout", "5"])

        # Do not replay operations after ambiguous client or transport errors.
        self.index += 1
        try:
            proc = subprocess.run(
                command,
                cwd=self.project,
                env=environment(self.project.parent),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
            )
            data = json.loads(proc.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            self.index = len(TOOLS)
            return tool_result("Adapter failed", True)
        if proc.returncode or data.get("ok") is not True:
            self.index = len(TOOLS)
            return tool_result("Challenge failed", True)
        if step == "run":
            self.sid = data["session_id"]
        if step == "doctor":
            data.pop("socket", None)
        return tool_result(data)

    def dispatch(self, request):
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
            return error(None, -32600, "Invalid request")
        method = request.get("method")
        if "id" not in request:
            if method == "notifications/initialized" and self.started:
                self.ready = True
            return None
        rid = request["id"]
        params = request.get("params", {})
        if not isinstance(params, dict):
            return error(rid, -32602, "Invalid parameters")
        if method == "initialize" and not self.started:
            self.started = True
            version = params.get("protocolVersion")
            result = {
                "protocolVersion": version if version in VERSIONS else VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "latch-challenge", "version": "1.0.0"},
            }
        elif method == "ping":
            result = {}
        elif not self.ready:
            return error(rid, -32600, "Initialization required")
        elif method == "resources/list":
            result = {"resources": []}
        elif method == "resources/templates/list":
            result = {"resourceTemplates": []}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            if params.get("name") not in [tool["name"] for tool in TOOLS]:
                return error(rid, -32602, "Unknown tool")
            result = self.call(params["name"], params.get("arguments", {}))
        else:
            return error(rid, -32601, "Method not found")
        return {"jsonrpc": "2.0", "id": rid, "result": result}


def error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def serve(project):
    challenge = Challenge(project)
    for line in sys.stdin:
        try:
            reply = challenge.dispatch(json.loads(line))
        except (ValueError, RecursionError):
            reply = error(None, -32700, "Parse error")
        if reply is not None:
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    serve(Path(sys.argv[1]).resolve(strict=True))
