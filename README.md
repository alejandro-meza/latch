<div align="center">

<h1><img src="resources/logo.svg" width="456" alt="latch"></h1>

**Give your AI agent a real terminal.**

latch runs interactive programs in a terminal that stays open between commands.<br>
Your agent types, waits and reads. You can join when it needs you.

[![CI](https://img.shields.io/github/actions/workflow/status/alejandro-meza/latch/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/alejandro-meza/latch/actions/workflows/ci.yml)
![Version 0.7.2](https://img.shields.io/badge/version-0.7.2-7c3aed?style=flat-square)
![Platform: Linux x86-64](https://img.shields.io/badge/platform-linux%20x86--64-7c3aed?style=flat-square&logo=linux&logoColor=white)
![Built with Rust](https://img.shields.io/badge/built%20with-rust-7c3aed?style=flat-square&logo=rust&logoColor=white)
[![License: MIT](https://img.shields.io/badge/license-MIT-7c3aed?style=flat-square)](LICENSE)

**English** · [Español](README_es.md)

[Install](#install) ·
[Quick start](#quick-start) ·
[For you](#for-you) ·
[For your agents](#for-your-agents) ·
[Documentation](#documentation)

</div>

## Why latch

Coding agents such as Claude Code and Codex often run commands through pipes, not in a
terminal. Many interactive programs notice the difference: they hang, fail or turn off
their menus. Even when one starts, the agent needs a way to come back to it later.

latch opens the program in a real terminal and keeps it running in the background. Each
step is then an ordinary shell command: start, type, wait for a pattern, read.

```mermaid
graph TD
    A["Your AI agent"] -->|"run, send,<br/>expect, output"| L["latch"]
    L --> S["Session: a real terminal<br/>that stays open"]
    Y["You"] -.->|"latch attach<br/>(tmux sessions)"| S
    S --> P["Interactive program"]
```

- **Sessions stay open.** A program keeps its state from one command to the next.
- **Full-screen programs work.** Arrow-key menus, `vim` and `htop` run in a hidden tmux.
- **You can step in.** Join a tmux session to log in or answer a question, then leave it
  running.
- **Made for scripts too.** `--json` returns one object per command, including errors.
- **One executable.** The background service starts by itself when it is needed.

## Install

latch runs on **Linux x86-64**. Install it from a checkout:

```bash
git clone https://github.com/alejandro-meza/latch
cd latch
./install.sh
latch version
```

The build needs Rust 1.91 or later and a few [system packages](rust/DISTRIBUTION.md#rebuild-and-test).
Running latch needs none of them. Install `tmux` as well if you want full-screen
programs, `latch attach` or `latch view`.

The commands go to `~/.local/bin`, which must be on your `PATH`. To use another location,
run `./install.sh --prefix /absolute/path`. If that directory already has a `latch` that
the installer does not manage, it is left in place and you are told.

Then teach your agents when and how to use latch:

```bash
latch skill install claude --user    # Claude Code, in all your projects
latch skill install agents --user    # Codex, Kimi, OpenCode and others
```

`latch-rs-ctl rollback` returns to the previous build and `latch-rs-ctl uninstall` removes
latch. The [distribution guide](rust/DISTRIBUTION.md) covers packages and upgrades.

## Quick start

With the skill installed, your agent runs these commands for you. To see how they work,
start a shell and ask it which terminal it is in:

```bash
# 1. Start an interactive program
latch run "sh -i"
#    → Session ID: a3f2b1c4   (use your own ID below)

# 2. Type a command, then wait for the reply
latch send a3f2b1c4 "tty" --enter
latch expect a3f2b1c4 "/dev/pts/[0-9]+" --timeout 5

# 3. Close the session
latch kill a3f2b1c4
```

The reply is a path such as `/dev/pts/3`: the program is in a real terminal. Through
a pipe, `tty` answers `not a tty`.

Three things to know:

- **The program is one quoted string**, as in `latch run "my-cli --verbose"`.
- **Reading consumes.** `run`, `expect` and `output` show new text once.
- **A timeout never closes a session.** `expect` returns 2, and you can wait again.

The [usage guide](guide/usage.md) explains patterns, key sequences, exit codes and
recovery.

## Choose a mode

| Mode | Command | Use it for |
|---|---|---|
| **PTY** | `latch run` | Programs that work line by line: prompts, numbered menus, plain output |
| **tmux** | `latch run --tmux` | Arrow-key menus and full-screen programs, or sessions you may want to join |
| **View** | `latch view` | A program that you want to watch in your own tmux |

PTY needs nothing else installed. `send`, `expect`, `output` and `kill` work with both
kinds of `run`. For example, this moves down one option in a menu and chooses it:

```bash
latch send a3f2b1c4 "\x1b[B\r"
```

## For you

### The panel

Run `latch` without arguments in a terminal:

<p align="center">
  <img src="resources/panel.png" width="660" alt="The latch panel: the logo, a READY status with two sessions running, and a menu with Sessions, Skill for agents, Background service, Language and Exit">
</p>

From here you can join, watch or close the sessions your agents have open, manage the
skill and stop the background service. The panel speaks English and Spanish.

### Join a session

```bash
latch attach a3f2b1c4                # watch and type
latch attach a3f2b1c4 --read-only    # only watch
```

This works with sessions started with `--tmux`. Press <kbd>Ctrl</kbd>+<kbd>]</kbd> to
leave the program running. Every other key goes to the program, so take turns with the
agent.

### Watch a program

```bash
latch view "docker stats"            # a new window in your tmux
latch view "docker stats" --split    # beside the current pane
```

`view` needs a tmux session of your own. The pane belongs to you: it is not a latch
session, and agents cannot control it through latch.

## For your agents

**The skill** ships inside the executable. Use `--project` instead of `--user` to install
it in one repository. After you update latch, `latch skill status` tells you which copies
are out of date.

**JSON output** is the stable way to read results from a script:

```bash
latch --json run "cat"
```

```json
{"backend":"pty","ok":true,"output":"","session_id":"a3f2b1c4","v":1}
```

The [JSON contract](rust/README.md#json-contract-v1) lists every field and error code.

**Namespaces** keep parallel workers apart. Each has its own sessions and background
service:

```bash
latch --agent reviewer run "my-cli"
latch --agent reviewer sessions
```

You can also set `LATCH_AGENT`. Namespaces prevent accidents, but they are not a security
boundary: any process of the same user can choose any name.

**Other ways to connect:** [project adapters](rust/HARNESSES.md) prepare one repository
for a specific agent. The optional [MCP server](rust/MCP.md) serves agents without shell
access and runs only the programs you list.

## Commands

| Command | Purpose |
|---|---|
| `latch` | Opens the panel |
| `latch run "<command>"` | Starts a session |
| `latch send <id> "<keys>"` | Types into a session |
| `latch expect <id> "<regex>"` | Waits for a pattern |
| `latch output <id>` | Reads new output |
| `latch attach <id>` | Opens a tmux session in your terminal |
| `latch kill <id>` | Closes one session |
| `latch sessions` | Lists the sessions |
| `latch view "<command>"` | Opens a program in your own tmux |
| `latch skill` | Installs, checks or removes the skill |
| `latch doctor` | Checks the setup without starting anything |
| `latch daemon status` | Shows the background service |
| `latch daemon stop` | Stops it and closes **all** the sessions of the namespace |

`latch <command> --help` shows the options.

## Documentation

| Document | Read it for |
|---|---|
| [Usage guide](guide/usage.md) | Reading output, patterns, keys, exit codes and recovery |
| [Distribution](rust/DISTRIBUTION.md) | Packages, upgrades, rollback and tested Linux systems |
| [Project adapters](rust/HARNESSES.md) | Preparing a repository for one agent |
| [MCP server](rust/MCP.md) and [setup](rust/MCP_SETUP.md) | Agents without shell access |
| [Development](rust/README.md) | Architecture, building, testing and the JSON contract |
| [Guaranteed behavior](rust/acceptance/README.md) | What each command promises, with the test that checks it |
| [Contributing](CONTRIBUTING.md) | Reporting problems and sending changes |

## History

latch began as a Python program that was never published. Since 0.4.0 it is a single Rust
executable.

## License

[MIT](LICENSE) © Alejandro Meza

<sub>Logo made with [logolith](https://github.com/alejandro-meza/logolith). [How latch uses it](resources/logolith).</sub>
