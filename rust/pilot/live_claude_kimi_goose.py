"""Configure isolated Claude Code, Kimi Code and Goose model trials."""

import json
from pathlib import Path
import shlex

from agent_result import _invalid_constant, _unique_object, kimi_text
from check_mcp_hosts import SERVER, TOOLS


_ERROR = "Invalid agent run result"
_MCP_TOOLS = sorted(f"mcp__{SERVER}__{name}" for name in TOOLS)


def _claude(t):
    t.mount(".claude/.credentials.json")
    config_dir = t.home / ".claude"
    config_dir.mkdir(exist_ok=True)
    t.env.update(
        CLAUDE_CONFIG_DIR=str(config_dir),
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        DISABLE_AUTOUPDATER="1",
        DISABLE_NONESSENTIAL_MODEL_CALLS="1",
        ENABLE_TOOL_SEARCH="false",
    )
    settings = {"disableAllHooks": True}
    user_settings = Path.home() / ".claude/settings.json"
    if user_settings.is_file():
        # Project only the model alias into the trial settings.
        profile = json.loads(user_settings.read_text())
        if not isinstance(profile, dict):
            raise ValueError("Invalid Claude settings")
        if (alias := profile.get("model")) is not None:
            if not isinstance(alias, str) or not alias:
                raise ValueError("Invalid Claude model alias")
            settings["model"] = alias
    (config_dir / ".claude.json").write_text('{"hasCompletedOnboarding":true}\n')
    profile = t.register(t.work / ".mcp.json")
    return [
        t.exe,
        "--restricted",
        "--print",
        "--output-format",
        "json",
        "--no-session-persistence",
        "--disable-slash-commands",
        "--settings",
        json.dumps(settings),
        "--tools",
        "",
        "--mcp-config",
        profile,
        "--strict-mcp-config",
        "--allowedTools",
        ",".join(_MCP_TOOLS),
        "--permission-mode",
        "dontAsk",
        "--permission-prompts",
        "none",
        "--",
        t.task,
    ]


def _kimi(t):
    t.mount(".kimi-code/config.toml")
    t.mount(".kimi-code/credentials")
    profile_dir = t.home / ".kimi-code"
    t.env.update(
        KIMI_CODE_HOME=str(profile_dir),
        KIMI_CODE_NO_AUTO_UPDATE="1",
        KIMI_DISABLE_TELEMETRY="1",
        KIMI_MCP_STARTUP_WAIT_MS="5000",
    )
    t.register(profile_dir / "mcp.json")
    agent = t.work / "latch-native-pilot.md"
    tools = "\n".join(f"  - {name}" for name in _MCP_TOOLS)
    agent.write_text(
        "---\nname: latch-native-pilot\n"
        "description: Runs the Latch native MCP challenge\n"
        f"tools:\n{tools}\nsubagents: []\n---\n\n"
        "Complete the user's challenge using the available native MCP tools.\n"
    )
    return [
        t.exe,
        "--agent-file",
        agent,
        "--output-format",
        "stream-json",
        "--prompt",
        t.task,
    ]


def _goose(t):
    config_dir = t.home / ".config"
    t.env.update(
        XDG_CONFIG_HOME=str(config_dir),
        GOOSE_DISABLE_KEYRING="1",
        GOOSE_DISABLE_SESSION_NAMING="true",
        GOOSE_MODE="approve",
        GOOSE_TELEMETRY_ENABLED="false",
    )
    t.mount(".config/goose/config.yaml")
    t.mount(".config/goose/custom_providers/custom_openrouter.json")
    t.inherit("OPENROUTER_API_KEY")
    profile = t.register(t.work / "latch-goose.yaml")
    # The configurator emits a YAML block containing a JSON stdio entry.
    prefix = f"  {SERVER}: "
    entry_line = next(
        (line for line in profile.read_text().splitlines() if line.startswith(prefix)),
        None,
    )
    if entry_line is None:
        raise ValueError("Goose Latch registration is missing")
    entry = json.loads(entry_line.removeprefix(prefix))
    extension = f"{SERVER}:{shlex.join([entry['cmd'], *entry['args']])}"
    permission = config_dir / "goose/permission.yaml"
    permission.parent.mkdir(parents=True, exist_ok=True)
    permission.write_text(
        json.dumps(
            {
                "user": {
                    "always_allow": sorted(f"{SERVER}__{name}" for name in TOOLS),
                    "ask_before": [],
                    "never_allow": [],
                }
            }
        )
    )
    return [
        t.exe,
        "run",
        "--no-profile",
        "--no-session",
        "--with-extension",
        extension,
        "--quiet",
        "--output-format",
        "json",
        "--text",
        t.task,
    ]


def configure(t):
    """Set up a disposable host profile and return its model command."""
    return {"claude": _claude, "kimi": _kimi, "goose": _goose}[t.host](t)


def _goose_text(result):
    metadata = result.get("metadata")
    messages = result.get("messages")
    if not isinstance(metadata, dict) or metadata.get("status") != "completed":
        raise ValueError(_ERROR)
    if not isinstance(messages, list) or not messages:
        raise ValueError(_ERROR)
    message = messages[-1]
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise ValueError(_ERROR)
    message_metadata = message.get("metadata", {})
    if not isinstance(message_metadata, dict) or message_metadata.get(
        "outputTokenLimitReached"
    ):
        raise ValueError(_ERROR)
    content = message.get("content")
    if not isinstance(content, list):
        raise ValueError(_ERROR)
    parts = []
    for block in content:
        if not isinstance(block, dict):
            raise ValueError(_ERROR)
        if block.get("type") in {"thinking", "redactedThinking"}:
            continue
        if block.get("type") != "text" or not isinstance(block.get("text"), str):
            raise ValueError(_ERROR)
        parts.append(block["text"])
    return "\n".join(parts)


def answer(host, stdout):
    """Return final assistant text from a successful structured result."""
    if host == "kimi":
        text = kimi_text(stdout)
    else:
        try:
            result = json.loads(
                stdout,
                object_pairs_hook=_unique_object,
                parse_constant=_invalid_constant,
            )
        except (ValueError, RecursionError):
            raise ValueError(_ERROR) from None
        if not isinstance(result, dict):
            raise ValueError(_ERROR)
        if host == "claude":
            if (
                result.get("type") != "result"
                or result.get("subtype") != "success"
                or result.get("is_error") is not False
            ):
                raise ValueError(_ERROR)
            text = result.get("result")
        elif host == "goose":
            text = _goose_text(result)
        else:
            raise ValueError(_ERROR)
    if not isinstance(text, str) or not text.strip():
        raise ValueError(_ERROR)
    return text
