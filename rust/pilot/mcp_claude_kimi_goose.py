"""Run native MCP checks through Claude Code, Kimi Code and Goose."""

import json
from pathlib import Path
import subprocess


LOOPBACK = "http://127.0.0.1:1"


def check(host, executable, workspace, env, _config, register):
    from check_mcp_hosts import local

    env = {
        **env,
        "HTTP_PROXY": LOOPBACK,
        "HTTPS_PROXY": LOOPBACK,
        "ALL_PROXY": LOOPBACK,
        "DO_NOT_TRACK": "1",
    }
    checks = {"claude": claude_check, "kimi": kimi_check, "goose": goose_check}
    version = local([executable, "--version"], workspace, env)
    return {"version": version, **checks[host](executable, workspace, env, register)}


def claude_check(executable, workspace, env, register):
    from check_mcp_hosts import SERVER, TOOLS, local, require

    env.update(
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        DISABLE_NONESSENTIAL_MODEL_CALLS="1",
    )
    profile = workspace / ".mcp.json"
    register(profile)
    registration = local([executable, "mcp", "get", SERVER], workspace, env)
    require(
        registration.startswith(f"{SERVER}:")
        and "Scope: Project config" in registration,
        "Claude Code did not recognize the project registration",
    )
    # Control requests exercise the SDK stream without sending a user message.
    requests = [
        {"subtype": "initialize"},
        {"subtype": "mcp_reconnect", "serverName": SERVER},
        {"subtype": "mcp_status"},
    ]
    result = subprocess.run(
        [
            executable,
            "--bare",
            "--mcp-config",
            profile,
            "--strict-mcp-config",
            "--print",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--no-session-persistence",
        ],
        cwd=workspace,
        env=env,
        input="".join(
            json.dumps(
                {
                    "type": "control_request",
                    "request_id": request["subtype"],
                    "request": request,
                }
            )
            + "\n"
            for request in requests
        ),
        text=True,
        capture_output=True,
        timeout=20,
    )
    require(result.returncode == 0, result.stderr.strip() or "Claude SDK stream failed")
    messages = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    (status,) = (
        event["response"]
        for event in messages
        if event.get("type") == "control_response"
        and event["response"]["request_id"] == "mcp_status"
    )
    require(status["subtype"] == "success", f"Claude MCP status failed: {status}")
    (server,) = status["response"]["mcpServers"]
    require(
        server["name"] == SERVER
        and server["status"] == "connected"
        and server["serverInfo"]["name"] == "latch-rs"
        and {tool["name"] for tool in server["tools"]} == TOOLS,
        "Claude SDK stream did not list the seven native tools",
    )
    return {
        "evidence": "discovery",
        "detail": (
            "The Claude SDK stream listed all seven tools from the explicitly "
            "loaded project profile."
        ),
    }


def open_acp_session(rpc, workspace):
    rpc.request(
        "initialize",
        jsonrpc=True,
        protocolVersion=1,
        clientCapabilities={},
        clientInfo={"name": "latch-pilot", "version": "1"},
    )
    return rpc.request("session/new", jsonrpc=True, cwd=str(workspace), mcpServers=[])[
        "sessionId"
    ]


def kimi_check(executable, workspace, env, register):
    from check_mcp_hosts import host_stream

    profile = Path(env["HOME"]) / ".kimi-code"
    env.update(
        KIMI_CODE_HOME=str(profile),
        KIMI_CODE_REGION_MARKER="off",
        KIMI_DISABLE_TELEMETRY="1",
        KIMI_MCP_STARTUP_WAIT_MS="5000",
        KIMI_MODEL_NAME="latch-pilot",
        KIMI_MODEL_PROVIDER_TYPE="openai",
        KIMI_MODEL_BASE_URL=f"{LOOPBACK}/v1",
        # ACP requires a nonempty provider key even to open a session. This
        # value has no validity and the pilot sends no prompt or login request.
        KIMI_MODEL_API_KEY="offline-test-placeholder",
    )
    register(profile / "mcp.json")
    with host_stream([executable, "acp"], workspace, env) as rpc:
        session = open_acp_session(rpc, workspace)
        rpc.request("session/close", jsonrpc=True, sessionId=session)
    return {
        "evidence": "discovery",
        "detail": (
            "The Kimi Code ACP session discovered all seven tools using a "
            "loopback provider fixture."
        ),
    }


def goose_check(executable, workspace, env, register):
    from check_mcp_hosts import (
        SERVER,
        TOOLS,
        assert_reaped,
        exercise,
        host_stream,
        require,
    )

    env.update(
        GOOSE_TELEMETRY_ENABLED="false",
        GOOSE_PROVIDER="ollama",
        GOOSE_MODEL="latch-pilot",
        OLLAMA_HOST=LOOPBACK,
    )
    register(Path(env["XDG_CONFIG_HOME"]) / "goose/config.yaml")
    with host_stream([executable, "acp"], workspace, env) as rpc:
        session = open_acp_session(rpc, workspace)
        params = {"sessionId": session, "extensionName": SERVER}
        listed = rpc.request("_goose/unstable/tools/list", jsonrpc=True, **params)
        require(
            {tool["name"] for tool in listed["tools"]}
            == {f"{SERVER}__{tool}" for tool in TOOLS},
            "Goose ACP did not list the seven native tools",
        )

        def call(tool, arguments):
            return rpc.request(
                "_goose/unstable/tools/call",
                jsonrpc=True,
                **params,
                name=f"{SERVER}__{tool}",
                arguments=arguments,
            )

        # Goose advertises form support and rejects the elicitation for this
        # direct ACP call because it has no interactive tool-call turn.
        pid = exercise(call, workspace, "approval_denied")
    assert_reaped(pid)
    return {
        "evidence": "calls",
        "detail": (
            "Goose ACP exercised all seven tools and cleaned up after disconnect. "
            "Goose rejected the approval form and Latch refused to launch."
        ),
        "permissions": "passed",
        "disconnect_cleanup": "passed",
    }
