"""Prepare disposable profiles for Kilo, OpenCode and Cline model turns."""

import json
from pathlib import Path
import re

from agent_result import _events, cline_text
from check_mcp_hosts import SERVER, TOOLS


def _object(value):
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object in the host profile")
    return value


def _profile(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("Could not read the configured host profile") from None
    return _object(value)


def _openrouter(t):
    """Project the configured OpenRouter model and its environment reference."""
    profile = _profile(Path.home() / ".config" / t.host / f"{t.host}.json")
    model = profile.get("model")
    if not isinstance(model, str) or not re.fullmatch(
        r"openrouter/[a-zA-Z0-9._:/#-]+", model
    ):
        raise ValueError(
            "This pilot requires an explicitly configured OpenRouter model"
        )
    providers = _object(profile.get("providers", profile.get("provider", {})))
    provider = _object(providers.get("openrouter", {}))
    options = _object(provider.get("settings", provider.get("options", {})))
    key_ref = "{env:OPENROUTER_API_KEY}"
    base_url = "https://openrouter.ai/api/v1"
    if (
        options.get("apiKey", key_ref) != key_ref
        or options.get("baseURL", base_url) != base_url
    ):
        raise ValueError(
            "Expected standard OpenRouter endpoint and environment authentication"
        )
    t.inherit("OPENROUTER_API_KEY")
    model_id = model.removeprefix("openrouter/").split("#", 1)[0]
    models = _object(provider.get("models", {}))
    model_settings = _object(models.get(model_id, {}))
    label = model_settings.get("name", model_id)
    if not isinstance(label, str):
        raise ValueError("Invalid configured model name")
    return {
        "model": model,
        "provider": {
            "openrouter": {
                "name": "OpenRouter",
                "options": {"apiKey": key_ref, "baseURL": base_url},
                "models": {model_id: {"name": label}},
            }
        },
    }


def configure(t):
    """Return the installed host command with an isolated MCP configuration."""
    t.env["DO_NOT_TRACK"] = "1"
    if t.host == "cline":
        data = t.home / ".cline/data"
        t.mount(".cline/data/secrets.json")
        t.mount(".cline/data/settings/providers.json")
        t.env["CLINE_LOG_ENABLED"] = "false"
        t.env["CLINE_TELEMETRY_DISABLED"] = "1"
        registration = t.register(data / "settings/cline_mcp_settings.json")
        t.env["CLINE_MCP_SETTINGS_PATH"] = str(registration)
        (data / "settings/global-settings.json").write_text(
            json.dumps({"autoUpdateEnabled": False, "telemetryOptOut": True}) + "\n",
            encoding="utf-8",
        )
        return [
            t.exe,
            "--json",
            "--auto-approve",
            "false",
            "--cwd",
            t.work,
            "--data-dir",
            data,
            "--",
            t.task,
        ]

    if t.host not in {"kilo", "opencode"}:
        raise ValueError("Unsupported MCP host")
    profile = _openrouter(t)
    t.env["OPENCODE_DISABLE_AUTOUPDATE"] = "true"
    tool_names = [f"{SERVER}_{tool}" for tool in sorted(TOOLS)]
    if t.host == "kilo":
        t.env["KILO_DISABLE_AUTOUPDATE"] = "true"
        # Kilo resolves environment references only in user configuration.
        provider = Path(t.env["XDG_CONFIG_HOME"]) / "kilo/kilo.json"
        provider.parent.mkdir(parents=True, exist_ok=True)
        provider.write_text(json.dumps(profile) + "\n", encoding="utf-8")
        profile = {}
        path = t.register(t.work / "kilo.json")
        profile["permission"] = {"*": "deny", **dict.fromkeys(tool_names, "allow")}
        profile["share"] = "disabled"
        profile["autoupdate"] = False
        args = ["run", "--pure", "--dir", t.work]
    else:
        config = Path(t.env["XDG_CONFIG_HOME"])
        path = t.register(config / "opencode/opencode.json")
        profile["permissions"] = [
            {"action": "*", "resource": "*", "effect": "deny"},
            *(
                {"action": name, "resource": "*", "effect": "allow"}
                for name in tool_names
            ),
        ]
        profile.update({"share": "disabled", "update": "disable", "automations": False})
        args = ["run", "--standalone"]
    registration = _profile(path)
    path.write_text(json.dumps({**registration, **profile}) + "\n", encoding="utf-8")
    return [t.exe, *args, "--format", "json", "--", t.task]


def answer(host, stdout):
    """Return terminal assistant text from the host's JSON lines."""
    if host == "cline":
        return cline_text(stdout)

    if host not in {"kilo", "opencode"}:
        raise ValueError("Unsupported MCP host")
    message_id = None
    parts = []
    finished = False
    for event in _events(stdout):
        kind = event.get("type")
        if kind == "error":
            raise ValueError("Host reported a model error")
        if kind not in {"step_start", "text", "tool_use", "step_finish"}:
            continue
        if finished:
            raise ValueError("Unexpected model event after the final step")
        part = event.get("part")
        if not isinstance(part, dict) or not isinstance(part.get("messageID"), str):
            raise ValueError("Invalid model message part")
        if part["messageID"] != message_id or kind == "step_start":
            message_id, parts, finished = part["messageID"], [], False
        if kind == "text":
            if not isinstance(part.get("text"), str):
                raise ValueError("Invalid model text")
            parts.append(part["text"])
        if kind == "tool_use":
            parts.clear()
        if kind == "step_finish":
            finished = part.get("reason") == "stop"
    text = "\n".join(parts)
    if not finished or not text.strip():
        raise ValueError("Missing completed model answer")
    return text
