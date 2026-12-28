"""Run model turns through the installed Pi, Lumo and Antigravity clients."""

import json
import os
from pathlib import Path

from agent_result import _events, _invalid_constant, _unique_object
from check_mcp_hosts import SERVER, TOOLS


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")


def model_settings(relative, *fields):
    """Preserve model selection without importing permissions or extensions."""
    try:
        settings = json.loads((Path.home() / relative).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(settings, dict):
        raise ValueError("Expected an object in the host settings")
    return {
        field: settings[field]
        for field in fields
        if isinstance(settings.get(field), str)
    }


def configure_pi(t):
    relative = Path(".pi/agent")
    profile = t.home / relative
    settings = model_settings(
        relative / "settings.json", "defaultProvider", "defaultModel"
    )
    write_json(profile / "settings.json", settings)
    t.register(profile / "mcp.json")
    t.mount(str(relative / "models.json"))
    if "AWS_BEARER_TOKEN_BEDROCK" in os.environ:
        t.inherit("AWS_BEARER_TOKEN_BEDROCK")
    else:
        t.mount(str(relative / "auth.json"))
    return [
        t.exe,
        "--agent-dir",
        profile,
        "--offline",
        "--no-session",
        "--no-approve",
        "--no-builtin-tools",
        "--no-extensions",
        "--extension",
        "builtin:mcp",
        "--no-skills",
        "--no-prompt-templates",
        "--no-themes",
        "--no-context-files",
        "--tools",
        ",".join(f"mcp__{SERVER}__{tool}" for tool in sorted(TOOLS)),
        "--append-system-prompt",
        "Emit exactly one tool call per assistant message. Wait for its result before "
        "emitting the next call. Never put two tool calls in one assistant message.",
        "--mode",
        "json",
        "--print",
        "--",
        t.task,
    ]


def configure_lumo(t):
    relative = Path(".lumo")
    profile = t.home / relative
    settings = model_settings(relative / "config.json", "provider", "model")
    write_json(profile / "config.json", settings)
    t.register(profile / "mcp.json")
    t.mount(str(relative / "providers.json"))
    if settings.get("provider") == "amazon":
        t.inherit("AWS_BEARER_TOKEN_BEDROCK")
    elif settings.get("provider", "lumo") == "lumo":
        t.inherit("LUMO_API_KEY")
        t.mount(str(relative / "credentials.json"))
        t.mount(str(relative / "account.json"))
    write_json(
        profile / "permissions.json",
        {
            "allow": [f"mcp-{SERVER}__{tool}" for tool in sorted(TOOLS)],
            "deny": ["bash__*", "filesystem__*", "web__*", "subagent__*"],
        },
    )
    t.env.update(LUMO_HOME=str(profile), LUMO_NO_UPDATE_CHECK="1")
    return [
        t.exe,
        "--cwd",
        t.work,
        "--no-sync",
        "--mode",
        "ask",
        "--output",
        "json",
        "--print",
        t.task,
    ]


def configure_agy(t):
    relative = Path(".gemini/antigravity-cli")
    profile = t.home / relative
    settings = model_settings(relative / "settings.json", "model", "modelProvider")
    settings["permissions"] = {
        "allow": [f"mcp({SERVER}/{tool})" for tool in sorted(TOOLS)],
        "deny": [
            "command(*)",
            "read_file(*)",
            "write_file(*)",
            "read_url(*)",
            "execute_url(*)",
        ],
    }
    write_json(profile / "settings.json", settings)
    (profile / "telemetry_force_disabled").touch()
    t.register(t.home / ".gemini/config/mcp_config.json")
    t.mount(str(relative / "antigravity-oauth-token"))
    t.env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "1"
    return [
        t.exe,
        "--disable-slash-commands",
        "--output-format",
        "json",
        "--log-file",
        profile / "pilot.log",
        "--print",
        t.task,
    ]


def configure(t):
    return {"pi": configure_pi, "lumo": configure_lumo, "agy": configure_agy}[t.host](t)


def answer_pi(stdout):
    message = {}
    settled = False
    for event in _events(stdout):
        if settled or event.get("type") == "error":
            raise ValueError("Unexpected Pi event")
        if event.get("type") == "agent_start":
            message = {}
        if event.get("type") == "message_end" and isinstance(
            event.get("message"), dict
        ):
            if event["message"].get("role") == "assistant":
                message = event["message"]
        if event.get("type") == "agent_settled":
            if event.get("aborted") is not False:
                raise ValueError("Pi did not confirm a successful turn")
            settled = True
    if not settled or message.get("stopReason") != "stop":
        raise ValueError("Pi did not complete the model turn")
    content = message.get("content")
    if not isinstance(content, list):
        raise ValueError("Invalid Pi assistant content")
    return "".join(
        part["text"]
        for part in content
        if isinstance(part, dict)
        and part.get("type") == "text"
        and isinstance(part.get("text"), str)
    )


def answer(host, stdout):
    if host == "pi":
        final = answer_pi(stdout)
    else:
        event = json.loads(
            stdout, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
        )
        if not isinstance(event, dict):
            raise ValueError(f"Invalid {host} output")
        if host == "lumo" and event.get("ok") is True:
            final = event.get("text")
        elif (
            host == "agy"
            and event.get("status") == "SUCCESS"
            and not event.get("error")
        ):
            final = event.get("response")
        else:
            raise ValueError(f"{host} did not complete the model turn")
    if not isinstance(final, str) or not final.strip():
        raise ValueError(f"{host} did not return a final answer")
    return final.strip()
