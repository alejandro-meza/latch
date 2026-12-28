# Usage guide

The details behind the [README](../README.md): how a session works, how to read from it and
what to do when something goes wrong.

[One full cycle](#one-full-cycle) ·
[Starting a program](#starting-a-program) ·
[Sending keys](#sending-keys) ·
[Reading output](#reading-output) ·
[Patterns](#patterns) ·
[Exit codes](#exit-codes) ·
[Joining](#joining-a-session) ·
[Watching](#watching-a-program) ·
[The panel](#the-panel) ·
[The skill](#the-skill) ·
[Scripts](#calling-latch-from-a-script) ·
[Namespaces](#namespaces-and-the-daemon) ·
[Recovery](#recovering-after-a-daemon-crash)

## One full cycle

Each arrow from the agent is one `latch` command. The program keeps running between them.

```mermaid
sequenceDiagram
    participant A as Agent
    participant L as latch
    participant P as Program
    A->>L: run --expect
    L->>P: start
    P-->>L: prompt
    L-->>A: ID and output
    A->>L: send
    L->>P: keys
    L-->>A: sent, no reply read
    A->>L: expect
    alt pattern found
        P-->>L: reply
        L-->>A: output, exit 0
    else timeout
        L-->>A: output so far, exit 2
        Note over A,L: Still open: expect again
    else program ended
        L-->>A: last output, exit 1
    end
    Note over A,P: When you no longer need it
    A->>L: kill
    L->>P: end
```

## Starting a program

- **The command is one string.** Quote it. PTY mode splits it into arguments without a
  shell, so use `sh -c '...'` for pipes, `&&` or `cd`. The tmux mode does run it through a
  shell.
- **Directory.** The program starts in your current directory, or in `--cwd <dir>`.
- **Environment.** The program inherits the umask and environment of the shell that ran
  `latch run`. Latch leaves out `TMUX`, `TMUX_PANE`, `COLUMNS`, `LINES`,
  `LATCH_RS_SOCKET` and `LATCH_AGENT`. Use `env -u VAR latch run ...` to omit another
  variable. With `--tmux`, `TERM`, `TMUX` and `TMUX_PANE` are those of the hidden tmux.
- **`--expect`** waits for the first prompt. If it does not appear in time, `run` warns and
  keeps the session.

## Sending keys

`latch send` decodes `\r`, `\n`, `\t`, `\b`, `\e`, `\xNN` and `\\`, so plain double quotes
work. Any other backslash is sent as is. `--raw` disables decoding, and `--enter` presses
Enter at the end.

| Key | Sequence |
|---|---|
| Arrow up | `\x1b[A` |
| Arrow down | `\x1b[B` |
| Arrow right | `\x1b[C` |
| Arrow left | `\x1b[D` |
| Enter | `\r` |
| Tab | `\t` |
| Ctrl+C | `\x03` |
| Ctrl+D | `\x04` |
| Escape | `\x1b` |

## Reading output

- **Reading consumes.** `run`, `expect` and `output` print pending text once. `send` never
  reads the reply.
- **Redraws replace.** In tmux, a wait returns only what was written since the last redraw,
  also on a timeout. A message that the program already erased is not in the output: wait
  for it with its own `expect`.
- **`latch output <id> --screen`** shows the whole visible screen of a `--tmux` session. It
  consumes nothing, works while an `expect` is waiting, and can be repeated.
- **One reader per session.** While an `expect` is waiting, another `output` can come back
  empty and another `expect` can time out. Sending is still possible.
- **`--strip-ansi`** removes terminal escapes and C1 controls from the text in
  `output`, including with `--screen`. In `run --expect` and `expect` it only
  affects matching: the printed text keeps them. Each `output` is cleaned separately, so an
  escape cut between two reads can leave a few stray characters.

Some prompts, such as the one of recent Python versions, redraw the line on every key. In
PTY mode that fills the output with escapes. Use `--tmux` for a clean screen.

## Patterns

Patterns are regular expressions, with lookahead and backreferences.

- `^` and `$` match the start and end of the whole capture. Put `(?m)` first to match per
  line, as in `'(?m)^>>> ?$'`.
- PTY lines end in `\r\n`. To match the end of a finished line use `\r?$`, as in
  `'(?m)^done\r?$'`.
- A program that echoes what you type also shows the text you just sent. Wait for something
  that only the reply contains, or for the next prompt.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success. Includes `run --expect` that timed out: it warns and keeps the session |
| 1 | Error. Includes a program that ended before the pattern appeared |
| 2 | `expect` timed out and the session is still active. Without `--json`, a missing or unknown argument also returns 2 |

A timeout never closes a session, and whatever was captured is printed. In tmux, that is
what was written since the last redraw.

## Joining a session

`latch attach <id>` opens the session in your own terminal, for example to log in or answer
a question that only you can. The bottom line shows the ID and tells you if the program has
ended. Do not send passwords or tokens with `latch send`. Other users on the
machine can see command arguments. Type them after `latch attach`.

- Press <kbd>Ctrl</kbd>+<kbd>]</kbd> to leave. The session keeps running. Every other key
  goes to the program, including Ctrl-C and tmux shortcuts.
- It works with `--tmux` sessions only, from a real terminal, and rejects `--json`. For
  another namespace, add `--agent NAME`.
- The session keeps its 200 by 50 size, so a smaller terminal shows only part of the
  screen, following the cursor.
- The agent can keep working. If you both type at once, the keys mix.

## Watching a program

```bash
latch view "docker stats"              # new window in your tmux
latch view "docker stats" --split      # split side by side
latch view "docker stats" --split -v   # split top and bottom
```

This needs a tmux session of your own (`tmux` or `tmux new-session`). The pane is not a
latch session, so `send`, `output` and `kill` do not apply to it. `view` rejects `--agent`
and refuses to run inside a `latch run --tmux` session, which you would not see.

## The panel

`latch` without arguments opens it.

- **Sessions** shows what your agents have open, in every namespace. Join one, only watch
  it, or close it. Joining needs a `--tmux` session.
- **Skill for agents** installs, updates or removes the skill, for all your projects or for
  one.
- **Background service** tells you if a daemon still runs an older version, and stops it.
- **Language** switches the panel between English and Spanish. `latch language es` does the
  same, and `LATCH_LANG` applies to one run. The commands stay in English.

In a pipe, with `LATCH_NO_MENU=1` or in a
[detected agent environment](../rust/README.md#panel), `latch` prints its help instead.

## The skill

```bash
latch skill install claude --user              # Claude Code, in all your projects
latch skill install claude agents --project    # Claude Code and the others, in this repository
latch skill status                             # where it is, and whether it is up to date
latch skill remove claude --user
```

`claude` writes to `.claude/skills`. `agents` writes to `.agents/skills`, the folder that
Codex, Kimi, OpenCode, Cline, Goose, Kilo, Pi and Antigravity share.
With `--project` and no directory, latch uses the first enclosing Git directory
if you own both it and its `.git` entry. Otherwise it uses the current
directory. If `.claude` or `.agents` is a symbolic link in the project, latch leaves it alone.

After you update latch, `status` marks the older copies. Install them again to update them.
A copy that someone edited is never replaced or removed without `--force`. Uninstalling
latch leaves the copies in place, so remove them first.

## Calling latch from a script

Use `--json`: a command prints one object, also when it fails. `mcp` is the exception: it
speaks its own protocol and rejects the option as plain text. `attach` needs a terminal, so
with `--json` it only returns an error object. This example is in Python, but any language
that can run a command will do.

```python
import json
import subprocess


def latch(*args):
    result = subprocess.run(["latch", "--json", *args], capture_output=True, text=True)
    return json.loads(result.stdout)


session = latch("run", "sh -i")["session_id"]
latch("send", session, "tty", "--enter")
print(latch("expect", session, "/dev/pts/[0-9]+", "--timeout", "5")["output"])
latch("kill", session)
```

The [JSON contract](../rust/README.md#json-contract-v1) lists every field and error code.

## Namespaces and the daemon

Sessions belong to a namespace. Without a selection, latch uses `default`. Give each
independent worker its own name, with `--agent` on every command or `LATCH_AGENT` in its
environment.

Each namespace has its own daemon, sessions, log and hidden tmux server under
`~/.latch-rs/NAME`, readable only by you. This separates workers from each other. It is not
a security boundary: any process of the same user can pick any name.

```bash
latch kill <id>        # end one session
latch daemon status    # is the daemon active, and with which sessions
latch daemon stop      # end the daemon and ALL sessions of the namespace
latch doctor           # check the setup without starting anything
```

A session whose program has ended appears as `dead`. Its final output can still be read, and
`latch kill <id>` removes it.

The log is `~/.latch-rs/NAME/.latch/daemon.log`, and the previous one is kept as
`daemon.log.1`. Session input and output are not logged.

## Recovering after a daemon crash

```mermaid
graph TD
    X["The daemon crashes"] --> P["PTY sessions"]
    X --> T["tmux sessions"]
    P --> PL["Lost: start the<br/>program again"]
    T --> TK["Programs keep running"]
    TK --> N["Run <b>latch sessions</b><br/>to start a new daemon"]
    N --> R["Recovered: same IDs,<br/>marked as adopted"]
```

Run `latch sessions` in the same namespace **before** anything else. Until then,
`latch daemon status` says that the daemon is not running, and `latch daemon stop` leaves
those programs running. PTY sessions cannot be recovered, because their terminal closes with
the daemon.
