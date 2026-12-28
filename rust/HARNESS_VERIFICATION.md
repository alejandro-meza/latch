# Agent trials

**2026-12-16 · Linux x86-64 · static package 0.3.0**

All ten harnesses have completed a synthetic PTY challenge in at least
one mode. Seven passed in the first round through their
[project adapters](HARNESSES.md#prepare-one-project), including Lumo with
interactive approvals. Kimi, Cline and Codex needed the follow-up trials
below. The recorded results are in two files, one for the
[first round](results/adoption.json) and one for the
[follow-up](results/harness-verification.json). These observations cover
one task with the configured providers and models. They do not establish
unattended operation or first-attempt reliability.

## The challenge

A synthetic program requires a TTY and prints a random challenge of eight
hex digits. The model must use the adapter to respond with the right
digits in the original session. Only then does the program generate a
random receipt. An [observer](pilot/observe.py) forwards the commands to
the generated adapter with a private HOME, TMPDIR and TMUX_TMPDIR and a
synthetic environment. It preserves the output and exit code of each
command.

The [verifier](pilot/adoption.py) checks six successful JSON v1 calls in
order: start the fixed program in a real PTY, read the challenge, send the
response, read the receipt, remove the same ID and verify an empty list.
It also checks the PTY backend, the session ID and an exact final receipt.
For automated runs a nonzero CLI exit also fails the trial. The recorder
assumes a cooperative agent.

## First round

| Harness | Standalone CLI result | Conditions and observations |
|---|---|---|
| Claude Code | Passed | Print mode, safe mode, Read and Bash for the project adapter. The first run passed all six operations. Its isolated PID namespace exited before supervisor cleanup, so the host stop command failed. The private directory was discarded. The runner now starts the daemon in the supervisor first. |
| Codex | Blocked | In workspace-write mode the tool could not reach the Unix socket, even with the temporary parent added. Automatic approval review denied execution outside the sandbox. See the separate active-session result below. |
| Kimi | Blocked | No adapter calls before the deadline. Streaming diagnostics showed a provider write in a read-only OAuth directory. A retry allowing temporary lock files also timed out. Account files stayed read-only. |
| Kilo | Passed | Plain run with external plugins disabled. |
| OpenCode | Passed | Standalone run using the explicit hint and a run-scoped shell permission for the project's adapter and instruction files. The first non-interactive run could not ask for permission. |
| Cline | Partial | Initially checked the list before closing. With explicit sequencing, all six calls passed and the list was empty. The JSON run result included commentary and multiple receipt strings. It failed the exact-answer check. |
| Goose | Passed | Sessionless run with the built-in developer extension and quiet output. |
| Pi | Passed | Explicit skill directory and read and bash tools. Session persistence, MCP and extensions were disabled. |
| Lumo | Passed with approvals | Interactive ask mode, sync disabled. Each of six shell commands was reviewed and approved separately. Print mode could not obtain approval. |
| Antigravity (agy) | Passed | Auto mode. One turn exceeded a 105-second print deadline after all six calls. A fresh run with a 175-second limit finished in about 55 seconds. |

The table records the outcomes after retries. Lumo was verified
interactively without recording a numeric exit code. The
[discovery matrix](HARNESSES.md#evidence-on-linux--2026-12-16) lists the
installed CLI versions. The prompt supplied the instruction path
explicitly. The CLIs used their configured providers and models without a
model override. The independent runs used temporary filesystems and
projects, read-only profile inputs, provider network access and bounded
execution. Some required their normal provider environment variables.
Latch received only synthetic variables. No model credentials or
transcripts are included here. A pass applies to the tested mode and task
only.

An active Codex session completed the receipt challenge using its shell
tool. In a separate trial a Codex subagent drove a Python REPL through
the static archive. An intentional PTY timeout returned 2 and preserved
the ID and interpreter state. The next expression returned 1093. A tmux
REPL returned 339 after two inputs. Its prompt could lose the trailing
space, causing a startup warning with the example of that time. The
[shared skill](../skills/latch-agent/SKILL.md) now matches both forms
with `(?m)^>>> ?$` and `--strip-ansi`. A
[regression test](pilot/test_adapters.py) runs that example on both
backends.

## Follow-up trials

| Harness | Mode | Observed outcome |
|---|---|---|
| Kimi 2.10.1 | Configured CLI profile, explicit skill directory and streaming JSON | Passed. The existing account worked. An earlier read-only profile had blocked a provider write. Plain text included extra CLI output. |
| Cline 3.0.76 | JSON events in an isolated Linux workspace | Passed with a marked final line. The prior trial reached an empty listing but included commentary in the reply. |
| Codex CLI 0.177.4 | Shell under the workspace-write policy | Blocked. The socket was visible. Connection returned EPERM. The same daemon responded immediately before and after the check. |
| Codex CLI 0.177.4 | Non-interactive exec with trial MCP tools | Blocked before the first tool ran because interactive approval was unavailable. |
| Codex CLI 0.177.4 | Ephemeral app-server thread, workspace-write, trial MCP server | Passed with each of six tool calls approved individually. |

The first structured Cline trial took about 13 seconds. One subsequent
launcher run stopped after a successful doctor call at the 105-second
deadline. A retry finished in 14.9 seconds. The cause of the delay is
unknown. A repeat Kimi run took 27.8 seconds. These times include model
requests and tool calls. To time Latch itself, see the
[measurements](README.md#measurements).

The [JSONL readers](pilot/agent_result.py) distinguish the final answer
from tool results and diagnostic messages. For Kimi the last assistant
answer precedes the CLI's resume hint. For Cline the final event must
be a single completed run result. Commentary requires an explicit
`FINAL: RECEIPT-…` line at the end. The verifier rejects contradictory
receipts, truncated events, a nonzero process status or a mismatch with
the independent adapter log. The manual procedure still expects just the
receipt.

The [MCP experiment](pilot/challenge_mcp.py) uses the
[stdio transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
and a [Codex MCP registration](https://developers.openai.com/codex/mcp/)
scoped to the app-server process. The server is a separate process from
the sandboxed shell. Its only tools are doctor, start the fixed challenge,
confirm eight digits, read the receipt, remove that session and list the
remaining sessions. They operate once in order. The server accepts no
program, path, environment, regular expression, arbitrary text or daemon
stop command from the model. A separate workspace holds the model thread.
The supervisor owns cleanup if a tool is declined or the trial fails.
It is a test fixture that only serves this challenge. The
[native MCP server](MCP.md) is the one to register in a host.

## Repeat the checks

The results above are from version 0.3.0. These commands test the
current one. Start at the checkout root, after the
[isolated setup](README.md#isolated-tests). Build the static package with
`./scripts/package-rust.sh static`, as the
[distribution guide](DISTRIBUTION.md#rebuild-and-test) explains.
Run these blocks in the same shell. The first command group calls no
models.

```bash
pkg=latch-rs-v0.7.2-x86_64-unknown-linux-gnu-static
work=$(mktemp -d)
(cd rust/dist && sha256sum --check "$pkg.tar.gz.sha256") &&
    tar -xzf "rust/dist/$pkg.tar.gz" -C "$work"
package="$work/$pkg"
.venv/bin/python -m pytest -q rust/pilot/test_agent_result.py \
    rust/pilot/test_adoption.py rust/pilot/test_adapters.py \
    rust/pilot/test_challenge_mcp.py
.venv/bin/python rust/pilot/codex_trial.py "$package"
```

The tests reject a wrong ID, an incomplete read, an invented receipt, an
early listing, missing cleanup and a nonzero exit. The last command uses
the installed Codex sandbox with a disposable profile. A blocked shell
reports `socket_permission_denied` and exits 1. Keep the active sandbox
policy in place.

### One manual trial

```bash
.venv/bin/python rust/pilot/adoption.py pi "$package"
```

Replace `pi` with one of the [ten adapter names](HARNESSES.md). The
runner prints a fresh project path and a prompt. In a second terminal
start the selected agent in that directory. For Pi, supply
`--skill .agents/skills`. Give the agent the printed task. Check the
commands against the task before approving them. Wait for the agent to
finish successfully and paste its single final reply into the runner.
Press Enter without a reply to abort. Run each trial only once per project.

The runner creates a temporary prefix, starts its own daemon and removes
both on normal exit or a handled interruption. This command never starts
a model. Starting an external CLI yourself uses that CLI's normal
permissions, billing, provider and history settings. The manual runner
checks the adapter evidence and the entered answer. It cannot verify the
identity or exit status of the separately launched CLI. The temporary
adapter uses `/usr/bin/python3` for observation and for the TTY exercise.
The package itself does not need Python.

### Live trials

**Live checks use provider accounts and may consume quota.** Run only
the desired command. The harness may keep its own normal account history.
The runner retains no conversation or credentials in its report.
Kimi uses its own profile, including normal provider cache writes.
Cline prompt mode can automatically approve commands. The supplied
[Linux launcher](pilot/cline_trial.sh) requires Bubblewrap, a compatible
CLI installation and the tested profile layout. It provides a disposable
home with selected read-only profile files and provider network access.
It fails if the isolation setup fails. Codex asks for individual approvals
in an interactive terminal. Declining a request ends the trial.

```bash
.venv/bin/python rust/pilot/adoption.py kimi "$package" --live-jsonl kimi
.venv/bin/python rust/pilot/adoption.py cline "$package" --live-jsonl rust/pilot/cline_trial.sh
.venv/bin/python rust/pilot/codex_trial.py "$package" --live-mcp
```

The temporary prefix and trial project are removed by each invocation.
Remove the extracted copy under `$work` when finished.

## Shell adapter or MCP

Use the packaged shell adapter wherever the harness can reach its daemon.
Use a fresh project, one adapter per harness and a single reader per
session. Wait for `kill ID` to finish before checking `sessions`. A
sandbox must permit access to the private daemon socket. Where it does
not, as in the Codex workspace-write policy, the
[native MCP server](MCP.md) runs outside the sandboxed shell and offers
approved programs only. The [live model trials](MCP_MODELS.md) cover that
route for all ten clients.
