# Latch in Rust

This is the implementation behind the `latch` command on Linux x86-64.
The [main README](../README.md) covers installation and everyday
use. This page covers building, namespaces, the daemon, the JSON
contract and the tests. The package installs the same executable as
`latch` and `latch-rs`.

For the optimized static and dynamic archives, see
[distribution, installation and rollback](DISTRIBUTION.md). It also lists
the Linux systems where the packages were tested. The
[project adapters](HARNESSES.md) connect an agent to Latch through its
shell tool. The [agent trials](HARNESS_VERIFICATION.md) show which
harnesses completed a live PTY task using the static package.

The optional [native MCP server](MCP.md) runs as
`latch-rs mcp --config /absolute/path/programs.json`. It owns private,
short-lived PTYs for approved programs. Use [mcp-setup](MCP_SETUP.md) to preview,
apply and undo the registration. The [ten-host checks](MCP_HOSTS.md)
distinguish discovery from verified tool calls. The [live model trials](MCP_MODELS.md)
cover a full challenge with each configured provider.

## Build the native client and daemon

The release build produces one executable. A managed PTY session uses
the native Linux APIs. Install tmux to use panes and full-screen TUIs.
Python is not needed. The version is the one in `rust/Cargo.toml`. Change it
with `scripts/bump.py`, which also updates `Cargo.lock`, commits and tags.

```sh
cargo build --manifest-path rust/Cargo.toml --locked --release
rust/target/release/latch-rs version
rust/target/release/latch-rs --agent codex --json doctor
```

The [project adapters](HARNESSES.md) select an agent automatically.

## Architecture

Every command is a short process. The daemon keeps the sessions between them.

```mermaid
flowchart TD
    C["latch commands<br/>one process each"]
    C <-->|"JSON over a private<br/>Unix socket"| D
    C -->|"latch view"| V["Your own tmux<br/>no session ID"]
    subgraph N["One namespace"]
        D["Daemon"] -->|"run"| P["PTY sessions"]
        D -->|"run --tmux"| T["Hidden tmux server"]
        T --> S["tmux sessions"]
    end
```

Each namespace has a daemon, socket and tmux server of its own. `view`,
`skill`, `language` and `version` use no daemon. The MCP server owns
separate PTYs.

### Inside a namespace

The first command in a namespace starts its daemon. A file lock makes two
commands that arrive together start only one. The daemon holds a second
lock for as long as it runs. The namespace directory has mode 0700. The
socket, the PID file and the log have mode 0600. The log is `daemon.log`
in `~/.latch-rs/NAME/.latch/`. Each start moves the previous log to
`daemon.log.1`.

The daemon reads one JSON request per connection, of at most 8 MiB, and
ignores connections from another user. Each connection has its own thread,
so one client can send the text that another is waiting for. A new session
gets an ID of eight hex digits from system randomness. It starts in the
caller's directory, or in the one given with `--cwd`, and with the caller's
environment and umask. The `new` request takes an optional integer `umask`
from 0 to 511 (`0o777`). If omitted, the program keeps the umask it inherits
from the backend. The variables `TMUX`, `TMUX_PANE`, `COLUMNS`, `LINES`,
`LATCH_AGENT` and `LATCH_RS_SOCKET` are left out. Names and values have to
be valid UTF-8.

### Backends

A PTY session is a child of the daemon in a terminal of 24 rows and 80
columns. Latch splits the command into arguments the way a shell splits
words, and runs it without a shell. For pipes and other shell operators,
name the shell yourself, as in `sh -c 'printf READY; cat'`.

A tmux session is a pane in the hidden tmux server of the namespace. The
command runs there under `$SHELL -c`, or `/bin/sh -c` if `SHELL` is not set,
so shell operators work.

## Interactive commands

Without a selection, commands use the managed namespace `default`. Choose
another name of 1–32 ASCII letters, digits, underscores or hyphens via
`--agent NAME` or `LATCH_AGENT`. The flag takes precedence.
Use a fresh name for each independent job.

```sh
(
  unset LATCH_RS_SOCKET
  export LATCH_AGENT="demo-$$"
  bin=rust/target/release/latch-rs
  "$bin" --json doctor
  "$bin" --json sessions
  "$bin" --json daemon status
  "$bin" --json daemon stop
)
```

Managed startup runs this same executable in a separate process. When a
namespace already has a responsive daemon, the client reuses it. In
`doctor`, the `daemon` field is `rust` when a daemon answers or a cold start
is possible. Doctor also checks for tmux. A ready agent can have
`running=false`. The `python` field is obsolete and always `false`. It stays
so that JSON v1 keeps its fields.

Each name gets its own daemon, lock, log, socket and tmux server under
`~/.latch-rs/NAME`. This prevents accidental cross-talk. Any process running
as the same user can select that name. `kill ID` removes one session.
`daemon stop`, or its short form `stop`, stops the managed daemon and ends
all its sessions. `daemon status` lists the sessions of a running daemon.
It never starts one and returns 0 in both cases.

Alternatively, set `LATCH_RS_SOCKET` to an absolute existing socket
without selecting an agent. This route never starts or stops a daemon.
An empty or relative value is
an error, and so is an unreachable socket, except that `daemon status`
reports it as not running and returns 0. It never falls back to `default`.
Combining it with an agent is also an error.

`view COMMAND` opens a program in the user's own tmux, in a new window or
with `--split` beside the current pane. Add `--vertical` or `-v` to split
top and bottom. It uses no daemon or namespace and creates no session. It
rejects `--agent`, ignores `LATCH_AGENT` and refuses to run inside a
`run --tmux` session. Its error codes are `usage`, `tmux_unavailable`,
`view` and `context`.

`attach ID` shows a `run --tmux` session in the caller's terminal and sends
it what is typed. `--read-only` only shows it. Ctrl-] detaches and returns
0. The session keeps its size, and a program that ends leaves its last
screen until the person detaches. It never starts a daemon. It needs a
terminal, so with `--json`, without a terminal or inside a `run --tmux`
session it fails with `usage`. A PTY session gives `unsupported`, and an
unknown ID or a namespace without a daemon gives `not_found`. A daemon
started by an older release has to be restarted.

Without a subcommand, the executable opens the [panel](#panel) if a person
is there to use it. Otherwise it prints the help.

Use `run` with a single command string and optional `--tmux`, `--cwd`,
`--expect`, `--strip-ansi` and `--timeout`. Pass the returned ID to
`send` with optional `--raw` or `--enter`. Use `expect` with a regex or
`output` to consume the response. Both take `--strip-ansi` to remove
terminal escapes and C1 controls. During waits it affects matching only.
A missed pattern returns 2 for `expect`, while
`run --expect` warns and returns 0 with the session ID. Check `sessions`
for process state and use `kill` to remove the session.

Use one reader per session. While a native `expect` owns the capture,
a second reader can time out in the queue. A concurrent `output` can
return an empty string. A writer can still send the text the first
reader is waiting for. On PTY, `output` drains available blocks within
a 200 ms budget. Keep reading for programs that continue producing text.
Check `sessions` and drain pending output if a tmux send fails after exit.

In tmux, a wait returns only the text written since the last redraw, also
on a timeout or EOF. A screen that the program clears is not kept, and a
line that the pane width split is returned whole. `output ID --screen`
returns the visible screen without consuming output. It also takes
`--strip-ansi`. It answers during a wait and after the program ends. A PTY
session rejects it with the code
`unsupported`. A daemon started by an older release rejects it too and
has to be restarted.

## Limits and recovery

**Patterns.** `expect` and `run --expect` take a regular expression in the
syntax of the [fancy-regex](https://docs.rs/fancy-regex) crate. That is
the syntax of the Rust `regex` crate plus lookaround and backreferences.
The daemon checks a pattern before it starts a session. An invalid one
fails with `invalid_pattern` and starts nothing. A pattern that backtracks
too much makes the wait fail with an error. Stripping ANSI sequences is
linear in the size of the capture.

**Timeouts.** A timeout is a number of whole seconds, 30 by default. It is
a budget for waiting, not a hard limit. Scheduling, the pattern and the
tmux commands add some latency. The time a reader spends queued behind
another reader counts toward its budget.

**Text.** PTY output is decoded as UTF-8. An invalid byte becomes U+FFFD.
A character that is cut between two reads is kept until the rest arrives.
Text session listings and errors escape terminal controls. Session output
keeps its controls unless cleaned with `output --strip-ansi`.

**Input.** If a PTY program stops reading and the terminal buffer fills,
`send` gives up after 100 ms with an error that says how many bytes were
written. Inspect the session before sending again. In tmux, `send` fails
if the program has already ended. Text longer than 8192 bytes goes to tmux
in several parts, split between characters. A `send` that succeeds does
not prove that the program read the input: it can exit while the text
arrives.

**Ended programs.** A session whose program ended stays in `sessions` with
`alive: false` and keeps its unread output. `kill ID` removes it and
releases that output. A wait on it returns `eof` with the text captured so
far. On PTY, a descendant that keeps the terminal open can delay that end.

**A daemon that dies.** PTY sessions end with their daemon. If a signal or
a crash ends the daemon, its tmux sessions keep running in the hidden
server. The next daemon of that namespace adopts them with the same IDs
and commands, and `sessions` shows them with `adopted: true`.
`daemon stop` is different: it ends every session and the tmux server.

## Panel

Without arguments, `latch` opens a panel for a person if stdin and stdout
are a terminal. It prints the help if `TERM` is unset or `dumb`, with
`LATCH_NO_MENU=1`, or if one of these variables shows that an agent runs it:
`CLAUDECODE`, `CLAUDE_CODE_CHILD_SESSION`, `CODEX_TOOL_CALL_ID`,
`CODEX_THREAD_ID`, `KILO_PID` or `AI_AGENT`. `latch --help` never opens it.

The panel reads the state every two seconds without starting a daemon. It
makes changes by running the public commands. Its texts are in `locales/`
and the logo is a [logolith export](../resources/logolith/README.md)
in `src/logo/`. The language is saved in
`$XDG_CONFIG_HOME/latch/language`, by default below `~/.config`.

## JSON contract v1

See [project adapters and discovery](HARNESSES.md) to use the shared
skill. The adapters include `--json` automatically. The raw binary accepts
the flag before or after a subcommand. Every command except `mcp` writes one
compact UTF-8 object to stdout with `v: 1` and `ok`. Parse the object even on a
nonzero exit. The client omits banners, styling and empty placeholders.
The `output` string preserves captured text including line endings.
Apply `--strip-ansi` to `output` if needed.

| Command | Response fields in addition to v and ok |
|---|---|
| `version` | `version` |
| `doctor` | `daemon`, `ready`, `running`, `python`, `tmux`, `socket` |
| `sessions` | `sessions` array with `id`, `command`, `alive`, `backend`, `adopted` |
| `run` | `session_id`, `backend`, `output`, plus `found` when waiting |
| `send`, `kill` | `session_id` |
| `expect` | `session_id`, `found`, `output` |
| `output` | `session_id`, `output` |
| `daemon status` | `running`, `sessions` and `daemon`, which is null when not running. `outdated` is true if the daemon runs another build than this client. It is absent when unknown |
| `language` | `language` of the panel and the `available` codes |
| `stop`, `daemon stop` | `stopped` |
| `view` | `pane_id`, `window_name`, `command` |
| `attach` | None: with `--json` it always fails with `usage` |
| `mcp-setup` | `host`, `file`, `receipt`, `status` (`preview`, `applied`, `unchanged` or `removed`) and, except after a removal, `registration` |
| `skill status`, `skill install`, `skill remove` | `version`, `project` (null outside one) and a `copies` array with `scope`, `destination`, `path`, `state` and, after a change, `result` |

The `state` of a skill copy is `missing`, `current`, `outdated` (written by
another release), `modified` (edited or written by something else) or
`linked`. The `result` is `installed`, `updated`, `unchanged`, `removed` or
`absent`. A `modified` copy fails with `skill_conflict` unless you add
`--force`. A `linked` one always fails. In the project scope, a symbolic link
at `.claude` or `.agents` also gives the state `linked`. The `project` and
`path` strings display invalid UTF-8 bytes as U+FFFD.

```json
{"backend":"pty","ok":true,"output":"","session_id":"ab123456","v":1}
{"code":"timeout","found":false,"ok":false,"output":"partial","session_id":"ab123456","v":1}
```

Exit 0 means success, including `run --expect` with a live process and
`warning: "timeout"`. Exit 2 means `expect` timed out (`code: "timeout"`).
Exit 1 returns a machine-readable `code`. Without `--json`, a missing
or unknown argument returns 2 instead of 1. Use `eof` for a process that ended
before a match and `unavailable` for failed readiness. Other codes carry a
`message` and include `usage`, `target`, `context`, `transport`, `daemon`,
`invalid_pattern`, `not_found`, `unsupported`, `stop`, `view`, `skill`,
`skill_conflict`, `mcp_setup` and `tmux_unavailable`.
If startup succeeded before a later error, use the returned ID. After transport failures inspect
`sessions` before retrying. A sent command might already have taken effect.

## Isolated tests

Both suites are written in pytest and run the release binary as a
separate process. They need tmux and an environment with pytest and
questionary. No `latch` package has to be installed.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install pytest questionary
cargo build --manifest-path rust/Cargo.toml --locked --release
.venv/bin/python -m pytest -q rust/acceptance
.venv/bin/python -m pytest -q rust/pilot
```

The [acceptance suite](acceptance/README.md) tests the binary from the
outside: the commands, the daemon, both backends, the panel and the skill
command. The suite in `pilot/` covers the MCP server, the project
adapters, the version script and regressions found along the way. Each test uses a fresh HOME, TMPDIR and
TMUX_TMPDIR, so neither suite touches your sessions. For a quick look at
one session, run

```sh
.venv/bin/python rust/pilot/sandbox.py demo
.venv/bin/python rust/pilot/sandbox.py demo --tmux
```

## Measurements

Keep the Cargo build, the suites and timing runs sequential. To compare two
builds, repeat the command with `LATCH_PILOT_BINARY` set to the other one.

```sh
.venv/bin/python rust/pilot/bench.py --output rust/target/bench.json
```

## History

Latch began as a Python program that was never published.
