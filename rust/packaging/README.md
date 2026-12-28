# Latch for Linux x86-64

One executable contains the client, daemon and PTY backend. The tmux
backend requires the system tmux command. The installer and manager use
Bash, GNU coreutils, cmp and flock. Cargo, Python and the development
checkout are unnecessary on the target machine.

## Install

Compare the archive checksum against the one from your trusted source
before extraction. Inside the extracted directory, run

```sh
./install.sh --verify
./install.sh
"$HOME/.local/bin/latch" version
"$HOME/.local/bin/latch-rs-ctl" status
```

The default prefix is `$HOME/.local`. Use `./install.sh --prefix /absolute/path`
to select a different one. The examples below assume its `bin` directory is
on PATH. The installer adds three launchers for the active release: `latch`,
`latch-rs` (the same executable) and `latch-rs-ctl` (the manager). If another
tool already owns `PREFIX/bin/latch`, the installer keeps that file, reports it
and finishes with the other two. `latch-rs-ctl status` shows whether `latch` is
managed, unmanaged or missing. To adopt the name later, move the other command
away and run the installer again. Shell startup files stay intact. `TARGET` records the build type. The dynamic variant needs
compatible GNU/Linux libraries. The static variant includes its C runtime.
Neither package changes system dependencies or installs tmux.

Each installation serves only the user who installed it. The installer
sets the user-owned directory `PREFIX/lib/latch-rs` to mode 0700 on
install and upgrade. If another process holds the prefix lock, the
installer and manager wait up to 30 seconds and report the locked prefix.

## Try the native client

```sh
latch-rs --agent trial --json run cat
latch-rs --agent trial --json sessions
```

Copy the returned `session_id` into `id` in the following example.

```sh
id=REPLACE_WITH_SESSION_ID
latch-rs --agent trial --json send "$id" hello --enter
latch-rs --agent trial --json expect "$id" hello --timeout 3
latch-rs --agent trial --json kill "$id"
latch-rs --agent trial stop
```

Use a fresh agent name for each independent job. Every invocation with
that name shares a private daemon under `~/.latch-rs/NAME`. Names separate
workflows within the same account. `stop` ends all sessions for that name.
Proceed when doctor reports `ready=true`. Its `python` field is obsolete and
always `false`. To preserve running sessions, clients reuse an existing daemon.

## Switch for one command or shell

```sh
latch-rs-ctl exec trial -- latch --json doctor
latch-rs-ctl exec trial -- bash --noprofile --norc
```

Inside this child shell, `latch` resolves to the selected Rust release,
even when `PREFIX/bin/latch` belongs to another tool. Exit the child to
restore normal command resolution. The child
inherits the chosen agent and clears any explicit test socket selector.
Use the same agent name for the duration of an interaction.

## Prepare a project

```sh
latch-rs-ctl prepare codex /path/to/existing/project
cd /path/to/existing/project
./.latch-agents/codex doctor
```

Choose claude, codex, kimi, kilo, opencode, cline, goose, pi, lumo or agy.
The adapter follows the installed client across upgrades. If automatic
discovery is unavailable, direct your harness to `.latch-agents/NAME.md`.
See SKILL.md for interactive use. Conflicting files require manual review.
The resolved project path must be free of terminal control characters.

## Update, roll back and remove

Run the new package's installer with the same prefix. The previous
release remains on disk. Use `latch-rs-ctl status` to inspect the release
IDs. `latch-rs-ctl rollback` swaps the current and preceding clients.
All launchers follow the active release. Installing over a release that
predates the `latch` launcher adds it.
The manifest digest distinguishes packages sharing the same CLI version.
An existing daemon continues running its own build. When its work has
finished, run `latch-rs --agent NAME stop`. The next session command will
start the selected release.

Use `latch-rs-ctl uninstall` to remove managed releases and launchers.
An unmanaged `latch` stays in place.
Removal refuses to proceed while a managed daemon, MCP server or command started
with `latch-rs-ctl exec` is using a release. Close your sessions, stop
their named daemons, and exit any scoped shells first. Project adapters,
skills and runtime data stay in place. Remove unused generated project
files separately after checking for local edits.

The manager belongs to the active release. After a rollback to a release
that predates the `latch` launcher, its `uninstall` does not know that link
and leaves it dangling. Run `latch-rs-ctl rollback` again before uninstalling,
or delete `PREFIX/bin/latch` afterwards.

If a filesystem error interrupts an update, rollback, or uninstall, the
manager restores the prior state when the filesystem permits it. If
restoration also fails, it reports the path to its staging directory.

## Optional MCP stdio server

Register the absolute path of `latch-rs` with arguments
`["mcp","--config","/absolute/private/programs.json"]` in a trusted host.
Create that operator-controlled file outside the agent workspace.
Use an existing private working directory in place of the example path.

```json
{"programs":{"echo":{"argv":["/usr/bin/cat"],"cwd":"/absolute/private/work","input_pattern":"[a-z]{1,12}"}}}
```

By default the host must confirm each launch and each input line via
MCP forms. Adding `"approval":"preapproved"` to this entry authorizes
repeated launches and lines matching the full pattern. Without a pattern,
preapproval permits launch only. Programs run with the user's permissions.
Choose trusted programs and directories. Avoid shells and interpreters.
The host owns these short-lived PTYs until disconnect. The packaged
SKILL.md describes the seven tools.

## Register MCP tools with a host

Choose the matching settings file in an existing trusted directory.
Close the host while changing it. For example, preview a Codex entry
with the operator policy above, then apply if the preview is correct.

```sh
bin="$HOME/.local/bin/latch-rs"
settings="$HOME/.codex/config.toml"
policy="/absolute/private/programs.json"
"$bin" mcp-setup codex --file "$settings" --config "$policy" --binary "$bin"
"$bin" mcp-setup codex --file "$settings" --config "$policy" --binary "$bin" --apply
```

Use the launcher path with `--binary` to follow upgrades. The default
uses the current executable's resolved path. The installation never
edits profiles automatically. Choose the active profile explicitly if
your host uses a custom location.

| Host | Example settings file |
| --- | --- |
| claude | `PROJECT/.mcp.json` |
| codex | `~/.codex/config.toml` |
| kimi | `~/.kimi-code/mcp.json` |
| kilo | `PROJECT/kilo.json` |
| opencode | `~/.config/opencode/opencode.json` |
| cline | `~/.cline/data/settings/cline_mcp_settings.json` |
| goose | `~/.config/goose/config.yaml` |
| pi | `~/.pi/agent/mcp.json` |
| lumo | `~/.lumo/mcp.json` |
| agy | `~/.gemini/config/mcp_config.json` |

Keep the hidden `.<filename>.latch-native.json` receipt beside the file.
To undo the example, close the host and run the following command before
uninstalling the package.

```sh
"$bin" mcp-setup codex --file "$settings" --remove
```

An unrelated registration or edits after setup cause a conflict. Review
the file and receipt manually in that case. Keep local paths and receipts
out of version control. Use strict JSON for JSON profiles. Each host
still controls project trust, authentication and approval prompts.
