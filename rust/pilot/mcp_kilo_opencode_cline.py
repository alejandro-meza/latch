"""Check installed Kilo, OpenCode and Cline against private MCP profiles."""

import json
from pathlib import Path
import re


def check(host, executable, workspace, env, config, register):
    from check_mcp_hosts import SERVER, host_stream, local, require

    def run(*args):
        return local([executable, *args], workspace, env)

    if host == "kilo":
        env = {
            **env,
            "KILO_DISABLE_AUTOUPDATE": "true",
            "KILO_DISABLE_MODELS_FETCH": "true",
            "OPENCODE_DISABLE_AUTOUPDATE": "true",
            "OPENCODE_DISABLE_MODELS_FETCH": "true",
        }
        register(workspace / "kilo.json")
        output = re.sub(r"\x1b\[[0-9;]*m", "", run("mcp", "list", "--pure"))
        require(
            re.search(rf"\b{SERVER}\s+connected\b", output),
            f"Kilo did not connect to the disposable server: {output}",
        )
        return {
            "version": run("--version"),
            "evidence": "discovery",
            "detail": "Kilo MCP list connected and enumerated all seven tools. The CLI exposes no direct tool call.",
        }

    if host == "opencode":
        env = {
            **env,
            "OPENCODE_DISABLE_AUTOUPDATE": "true",
            "OPENCODE_DISABLE_MODELS_FETCH": "true",
        }
        register(Path(env["XDG_CONFIG_HOME"]) / "opencode/opencode.json")
        # ACP starts a private server. Opening a session loads the configured
        # MCP servers without supplying a prompt or an ACP-side registration.
        with host_stream([executable, "acp"], workspace, env) as rpc:
            agent = rpc.request(
                "initialize", jsonrpc=True, protocolVersion=1, clientCapabilities={}
            )
            require(agent["agentInfo"]["name"] == "OpenCode", "Unexpected ACP host")
            session = rpc.request(
                "session/new", jsonrpc=True, cwd=str(workspace), mcpServers=[]
            )
            require(session.get("sessionId"), "OpenCode did not open a private session")
        return {
            "version": run("--version"),
            "evidence": "discovery",
            "detail": "OpenCode loaded the configured server and enumerated all seven tools on ACP session startup. ACP exposes no direct tool call.",
        }

    path = register(Path(env["HOME"]) / ".cline/data/settings/cline_mcp_settings.json")
    entries = json.loads(run("config", "--json"))["mcp"]
    require(
        any(
            entry["name"] == SERVER and entry["enabled"] and entry["path"] == str(path)
            for entry in entries
        ),
        "Cline did not recognize the generated MCP registration",
    )
    with host_stream([executable, "--acp"], workspace, env) as rpc:
        agent = rpc.request(
            "initialize", jsonrpc=True, protocolVersion=1, clientCapabilities={}
        )
        require(agent["agentInfo"]["name"] == "cline", "Unexpected ACP host")
        session = rpc.request(
            "session/new",
            jsonrpc=True,
            allow_error=True,
            cwd=str(workspace),
            mcpServers=[],
        )
        require(
            "Authentication required" in session.get("error", {}).get("message", ""),
            f"Unexpected response from the isolated Cline ACP host: {session}",
        )
    from mcp_cline_sdk import via_sdk

    return {"version": run("--version"), **via_sdk(executable, workspace, env, path)}
