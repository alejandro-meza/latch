# Register the native MCP server

Use `latch-rs mcp-setup` to add one local stdio server named
`latch_native` to a chosen profile. It works without a running daemon,
Python or a model. The package installer and the regular shell adapter
leave MCP settings alone. See [host checks](MCP_HOSTS.md) for what each
installed client actually exercised.

## Preview and apply

1. Prepare an operator-controlled [program policy](MCP.md#try-an-echo-session)
   with absolute paths. Keep the policy and binary outside writable
   agent workspaces. Keep interactive approval unless the operator
   explicitly authorizes a bounded program and its input pattern.
2. Close the host. Choose its active profile from the table below.
   Use an existing, trusted directory owned by your account. Replace
   `PROJECT` with an absolute project path. Use a private local copy of
   project settings and keep the receipt out of version control.
3. Preview the proposed entry. For an installed release the stable launcher
   follows upgrades. Without `--binary`, the current resolved executable
   path is recorded and remains pinned to that build.

```sh
bin="$HOME/.local/bin/latch-rs"
policy="$HOME/.config/latch/programs.json"
profile="$HOME/.codex/config.toml"
"$bin" --json mcp-setup codex --file "$profile" --config "$policy" --binary "$bin"
```

The preview prints the host, paths and proposed entry. Review them before
adding `--apply`. To select another host, change both the name and file.

```sh
"$bin" --json mcp-setup codex --file "$profile" --config "$policy" --binary "$bin" --apply
```

Restart the host, review any trust or approval prompts and look for the
seven tools. Use `latch_doctor` to inspect aliases. Approval is required
for individual runs and sends by default. A host that cannot present
forms gets a refusal for those actions. The configurator grants no
project trust, adds no shell permission and starts no provider.

| Host | Example settings path | Registration location |
| --- | --- | --- |
| Claude Code `claude` | `PROJECT/.mcp.json` | `mcpServers` with stdio type |
| Codex `codex` | `$CODEX_HOME/config.toml` or `~/.codex/config.toml` | `mcp_servers` table |
| Kimi Code `kimi` | `~/.kimi-code/mcp.json` | `mcpServers` with stdio transport |
| Kilo `kilo` | `PROJECT/kilo.json` | `mcp` with local command array |
| OpenCode `opencode` | `~/.config/opencode/opencode.json` | `mcp.servers` with local command array |
| Cline `cline` | `~/.cline/data/settings/cline_mcp_settings.json` | `mcpServers` with nested transport |
| Goose `goose` | `~/.config/goose/config.yaml` | `extensions` with stdio cmd and args |
| Pi `pi` | `~/.pi/agent/mcp.json` | `mcpServers` with direct exposure |
| Lumo `lumo` | `~/.lumo/mcp.json` | `mcpServers` |
| Antigravity `agy` | `~/.gemini/config/mcp_config.json` | `mcpServers` |

The installed versions and actual profile scopes are listed in the
[verification report](MCP_HOSTS.md). Honor custom profile locations.
In particular, the Kilo check uses a project profile. New Kilo documents
include its schema URL so the client can open the file without rewriting
it. In a disposable test, Kilo 7.8.40 rewrote a new global profile and
added a Bash permission. Avoid a fresh global profile for that test.

## Undo and recover

Close the host and use the same host and settings path. This also works
if the original policy is unavailable.

```sh
"$bin" --json mcp-setup codex --file "$profile" --remove
```

- An unchanged registration returns `unchanged` on repeated application.
  Removal restores the exact original bytes or deletes a file created by
  the configurator. Remove before changing the policy path or executable
  path. Editing the policy contents alone only requires reconnecting.
- The adjacent `.<filename>.latch-native.json` receipt records the host,
  SHA-256 digests and the inserted byte range. It contains no backup of
  the profile. Keep this private file until removal. An interrupted
  publication with the original profile intact can be retried or removed.
- A foreign entry, missing ownership receipt or unexpected edit prevents
  automatic removal. Review the current profile, manually remove just the
  intended registration if necessary and reconcile the receipt. Never
  overwrite a newer profile with an old copy just to satisfy the check.
- Setup uses a directory lock for concurrent setup commands and atomic
  publication in that directory. Other programs may ignore the lock.
  Keep hosts and external editors closed during changes. Existing regular
  files must belong to the caller. The configurator preserves ordinary
  permission bits. Use a separate profile for files with special ACLs,
  extended attributes or linked paths.
- Profiles are limited to 4 MiB of UTF-8. Use strict JSON, a Codex TOML
  table or a Goose top-level YAML extension map. Unsupported layouts,
  duplicate keys on the JSON registration path and links are rejected.
  Errors return a nonzero status. Use `--json` for the v1 envelope.

To keep using a shell integration, leave its [project adapter](HARNESSES.md)
in place. The two transports have independent session lifetimes.
