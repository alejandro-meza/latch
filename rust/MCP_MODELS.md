# Native MCP with live models

**2026-12-16 · Linux x86-64 · static package 0.3.0**

All ten installed clients completed one verified PTY exercise with their
configured models. Nine used a non-interactive CLI. Cline used its ACP
interface and a policy limited to this exercise. The earlier
[host checks](MCP_HOSTS.md) cover discovery, direct calls and refusals.
These [model results](results/mcp-models.json) add evidence that the
models themselves chose the right calls, read the responses and returned
a fresh receipt. Several paths needed adjustments or retries. One success
per path establishes neither first-attempt reliability nor suitability for
arbitrary programs.

| Client | Successful turn | Conditions and earlier attempts |
|---|---:|---|
| Claude Code 2.1.348 | 10.7 s | Restricted print mode with the trial server, explicit MCP tools and JSON result. |
| Codex 0.177.4 | 33.6 s | Ephemeral exec with the read-only shell sandbox. Default and automatic approval modes stopped before any native call. The disposable profile explicitly approved the seven tools on this server. |
| Kimi Code 2.10.1 | 23.1 s | A custom agent exposed only the seven tools. The read-only credentials run failed during provider writes. The successful run allowed Kimi to persist its normal credential refresh. |
| Kilo 7.8.40 | 14.0 s | Pure mode with the MCP entry in the project. Moving the provider environment reference to the temporary user profile fixed a configuration error. |
| OpenCode 2.4.5 | 10.9 s | Standalone run with a disposable provider profile and scoped permissions. |
| Cline 3.0.76 | 13.1 s | Standard prompt mode with automatic approval disabled produced no calls. ACP ran the model with eight one-time policy decisions. |
| Goose 1.62.0 | 12.1 s | Sessionless extension. Two runs made eight calls but the output reader rejected the extra text. Quiet mode yielded a complete JSON document. |
| Pi 1.10.0 | 7.2 s | Direct MCP tools with built-ins disabled. The initial turn paired calls concurrently and failed verification. A system instruction requested one call per message. |
| Lumo 0.6.4 | 10.1 s | Ask mode, sync disabled and seven named tools permitted in a temporary profile. |
| Antigravity 1.5.31 | 82.4 s | Print mode with an explicit tool list and a successful terminal JSON response. |

Times include startup, model requests, tool calls and shutdown. These
measurements used the same [static archive](DISTRIBUTION.md) and the
installed providers. They are unsuitable for ranking models or measuring
Latch latency. To time Latch itself, see the
[measurements](README.md#measurements).

## What counts as a pass

The [runner](pilot/model_trial.py) creates a temporary profile with
`mcp-setup`. The [stdio relay](pilot/model_relay.py) forwards requests
to the packaged Rust binary. It implements no tools. The only configured
program is the [TTY challenge](pilot/adoption.py), with the full input
pattern `confirm [0-9a-f]{8}`. The pilot requires a successful exit and
exactly eight ordered calls on one native connection.

1. Discover the challenge alias with `latch_doctor` and start it with
   `latch_run`.
2. Read the random eight-digit hex challenge with `latch_expect`.
   Send the exact confirmation using `latch_send`.
3. Read a new 16-digit hex receipt with `latch_expect` and verify that
   `latch_output` returns an empty buffer.
4. Close the original ID using `latch_kill` and check that
   `latch_sessions` is empty. Return the receipt in the final answer.

The verifier matches request IDs, arguments, native results, PTY identity
and final answer. A receipt in a tool result alone cannot pass. The Cline
[ACP client](pilot/live_cline_acp.py) sends the prompt to Cline and
selects `allow_once` only for expected operations in that ACP session.
This is a programmatic test policy. No human approval flow was exercised.
The pilot assumes cooperative clients and a trusted executable. It
records the trial server's activity and cannot attest to every action
inside a host.

## Repeat one live turn

**These commands use the configured provider and can consume quota.**
Start at the repository root. The Linux pilot requires Python 3.11+,
Bubblewrap at `/usr/bin/bwrap`, working unprivileged namespaces and the
chosen client with its usual runtime. Use only a trusted package. The
current profile readers target the layouts in the table. In particular,
Codex uses the default OpenAI provider, Kilo and OpenCode use configured
OpenRouter models, and Pi and Lumo use the existing Amazon profiles.
The pilots do not install models or change the user's MCP registrations.
The results above are from version 0.3.0. These commands test the current one.

```bash
pkg=latch-rs-v0.7.2-x86_64-unknown-linux-gnu-static
work=$(mktemp -d)
(cd rust/dist && sha256sum --check "$pkg.tar.gz.sha256") &&
    tar -xzf "rust/dist/$pkg.tar.gz" -C "$work" &&
    export LATCH_PILOT_BINARY="$work/$pkg/latch-rs"
```

With the verified binary selected, choose one command. The standard CLI
form also accepts `codex`, `kilo`, `opencode`, `goose`, `pi`, `lumo` and
`agy`. Without the environment override the runner uses the release build.

```bash
.venv/bin/python rust/pilot/model_trial.py claude --live
.venv/bin/python rust/pilot/model_trial.py cline --live --cline-acp
.venv/bin/python rust/pilot/model_trial.py kimi --live --kimi-refresh
```

Each invocation creates a new workspace, home, temporary files and PID
namespace. Provider network access stays available. The launcher exposes
selected host settings and credentials read-only and passes selected
provider variables. **Only `--kimi-refresh` permits normal writes to the
existing Kimi credentials directory.** Omit it to keep that directory
read-only. The server receives a synthetic environment. Host permissions
are scoped to disposable profiles. The 150-second host deadline bounds
the run. The runner discards its local trace, including the challenge
and receipt, and prints one summary. Providers can retain their normal
account history. Remove the extracted copy when finished.

## Offline verification · 2026-12-20

All 59 focused checks passed with the static binary identified in the
[trial results](results/mcp-models.json). These checks use synthetic
profiles, recorded event shapes and a real local PTY. They cover incorrect
expect patterns, conflicting completion events, extra answer text and
truncated logs during a timeout. The verifier now rejects those ambiguous
turns and preserves the observed process failure when a log is incomplete.
The December 16 live trials predate these checks. Their disposable traces
were discarded, so applying the stricter criteria to all ten clients
requires fresh provider turns.

After the [isolated setup](README.md#isolated-tests), use the
extracted binary selected above or the local release build.

```bash
.venv/bin/python -m pytest -q rust/pilot/test_model_*.py rust/pilot/test_live_*.py
```
