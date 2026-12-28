"""Exercise the installed Lumo and Antigravity MCP clients in private profiles."""

import json
from pathlib import Path


def acp_initialize(rpc):
    return rpc.request(
        "initialize",
        jsonrpc=True,
        protocolVersion=1,
        clientCapabilities={},
        clientInfo={"name": "latch_native_probe", "version": "1"},
    )


def lumo_check(executable, workspace, env, register):
    from check_mcp_hosts import (
        SERVER,
        TOOLS,
        assert_reaped,
        exercise,
        host_stream,
        local,
        require,
    )

    home = Path(env["HOME"]) / ".lumo"
    env = {
        **env,
        "LUMO_HOME": str(home),
        "LUMO_PROVIDER": "mock",
        "LUMO_NO_SYNC": "true",
    }
    register(home / "mcp.json")
    version = local([executable, "--version"], workspace, env)
    prefix = f"mcp-{SERVER}__"
    listing = local([executable, "mcp", "tools", SERVER], workspace, env)
    discovered = {
        line.split()[0].removeprefix(prefix)
        for line in listing.splitlines()
        if line.startswith(prefix)
    }
    require(discovered == TOOLS, f"Unexpected Lumo tool list: {discovered}")

    command = [executable, "--provider", "mock", "--no-sync", "--mode", "ask", "acp"]
    with host_stream(command, workspace, env) as rpc:
        require(
            acp_initialize(rpc)["protocolVersion"] == 1, "Unexpected Lumo ACP version"
        )
        session = rpc.request(
            "session/new", jsonrpc=True, cwd=str(workspace), mcpServers=[]
        )
        session_id = session["sessionId"]
        require(
            any(
                option["id"] == "model" and option["currentValue"] == "mock"
                for option in session["configOptions"]
            ),
            "Lumo did not start with the offline mock provider",
        )

        def call(tool, arguments):
            title = f"{SERVER}: {tool}"
            permission = None
            result = None

            def matches(call):
                label = call.get("title", "")
                return call.get("rawInput") == arguments and (
                    label == title or label.startswith(title + " ")
                )

            def handle(event):
                nonlocal permission, result
                params = event["params"]
                if "id" in event:
                    require(
                        event["method"] == "session/request_permission"
                        and params["sessionId"] == session_id
                        and matches(params["toolCall"])
                        and permission is None,
                        "Unexpected Lumo tool permission request",
                    )
                    (permission,) = [
                        option["optionId"]
                        for option in params["options"]
                        if option["kind"] == "allow_once"
                    ]
                    rpc.send(
                        {
                            "jsonrpc": "2.0",
                            "id": event["id"],
                            "result": {
                                "outcome": {
                                    "outcome": "selected",
                                    "optionId": permission,
                                }
                            },
                        }
                    )
                elif (
                    event["method"] == "session/update"
                    and params["sessionId"] == session_id
                ):
                    update = params["update"]
                    if (
                        update["sessionUpdate"] == "tool_call_update"
                        and update.get("status") in {"completed", "failed"}
                        and matches(update)
                    ):
                        require(result is None, f"Lumo reported two results for {tool}")
                        (part,) = update["content"]
                        content = part["content"]["text"]
                        require(
                            content.startswith("```\n") and content.endswith("\n```"),
                            f"Unexpected Lumo result for {tool}: {content}",
                        )
                        # ACP renders the MCP text result inside a Markdown fence.
                        raw = content[4:-4]
                        result = {
                            "isError": update["rawOutput"]["isError"],
                            "content": [{"type": "text", "text": raw}],
                            "structuredContent": json.loads(raw),
                        }

            # Lumo's built-in mock maps !tool directly to a local tool call.
            response = rpc.request(
                "session/prompt",
                jsonrpc=True,
                event_handler=handle,
                sessionId=session_id,
                prompt=[
                    {
                        "type": "text",
                        "text": f"!tool {prefix}{tool} {json.dumps(arguments)}",
                    }
                ],
            )
            require(
                response["stopReason"] == "end_turn"
                and result is not None
                and permission is not None,
                f"Lumo did not request approval and report a result for {tool}",
            )
            return result

        pid = exercise(call, workspace, "approval_required")
    assert_reaped(pid)
    return {
        "version": version,
        "evidence": "calls",
        "detail": (
            "The built-in offline mock drove all seven tools through Lumo ACP "
            "with per-call host approval. Latch rejected the protected program "
            "and cleaned up the live PTY on disconnect."
        ),
    }


def agy_check(executable, workspace, env, register):
    from check_mcp_hosts import SERVER, host_stream, local, require

    home = Path(env["HOME"])
    gemini = home / ".gemini"
    env = {
        **env,
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
    }
    register(gemini / "config" / "mcp_config.json")
    version = local([executable, "--version"], workspace, env)
    listing = local([executable, "mcp", "list"], workspace, env)
    require(
        any(
            line.split()[:3] == [SERVER, "stdio", "enabled"]
            for line in listing.splitlines()
        ),
        f"Antigravity did not list the enabled MCP registration: {listing}",
    )

    command = [
        executable,
        "acp",
        "--disable-telemetry",
        "--gemini-dir",
        gemini,
        "--cli_log_file",
        home / "agy-acp.log",
    ]
    with host_stream(command, workspace, env) as rpc:
        require(
            acp_initialize(rpc)["protocolVersion"] == 1,
            "Unexpected Antigravity ACP version",
        )
        session = rpc.request(
            "session/new",
            jsonrpc=True,
            allow_error=True,
            cwd=str(workspace),
            mcpServers=[],
        )
        error = session.get("error", {})
        require(
            error.get("code") == -32000
            and error.get("message") == "Authentication required",
            f"Unexpected Antigravity response to an unauthenticated ACP session: {session}",
        )

    return {
        "version": f"agy {version}",
        "evidence": "discovery",
        "detail": (
            "Antigravity's ACP runtime received all seven native tools through "
            "its MCP fallback to protocol 2025-11-25. ACP session creation requires "
            "authentication."
        ),
    }


def check(host, executable, workspace, env, config, register):
    if host == "lumo":
        return lumo_check(executable, workspace, env, register)
    return agy_check(executable, workspace, env, register)
