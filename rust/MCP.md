# Native MCP server

Use this optional Linux stdio server for an interactive task whose programs
and permitted inputs you can specify in advance. The same Rust executable
runs the server and owns the PTYs. It needs neither Python nor tmux.
Use the [shell adapter](HARNESSES.md) for persistent sessions, arbitrary
commands or full-screen programs. See [host verification](MCP_HOSTS.md)
for the ten client paths tested. The [setup guide](MCP_SETUP.md) covers
automatic registration, profile locations and removal. If another process
holds the settings directory lock, `mcp-setup` waits up to 30 seconds and
reports the locked directory.

## Try an echo session

Create a private directory outside any agent-writable checkout and save
this JSON as an operator-controlled file there. Replace the example
working directory with an existing, trusted absolute directory.

```json
{
  "programs": {
    "echo": {
      "argv": ["/usr/bin/cat"],
      "cwd": "/absolute/private/work",
      "input_pattern": "[a-z]{1,12}"
    }
  }
}
```

Use an absolute executable path in the host's stdio registration. A host
that accepts a JSON server entry can use the following fields.

```json
{
  "command": "/absolute/path/latch-rs",
  "args": ["mcp", "--config", "/absolute/private/programs.json"]
}
```

The host starts one process per connection. Running this command by hand
waits for JSON-RPC input. Keep the configuration and the programs it
references under operator control. Restart the connection to reload it.
The binary ignores daemon environment selectors in this mode and rejects
the CLI flags `--json` and `--agent`.

| Tool | Example arguments | Result |
| --- | --- | --- |
| `latch_doctor` | `{}` | Aliases, form support and session limit |
| `latch_run` | `{"program":"echo"}` | A new `session_id` immediately after launch |
| `latch_send` | `{"session_id":"ID","text":"hello"}` | Sends one literal line with Enter |
| `latch_expect` | `{"session_id":"ID","pattern":"hello","timeout_ms":2000}` | Captured output including the match |
| `latch_output` | `{"session_id":"ID"}` | Remaining output, possibly empty |
| `latch_kill` | `{"session_id":"ID"}` | Closes and removes that session |
| `latch_sessions` | `{}` | Remaining IDs, aliases and liveness |

Replace ID with the returned value throughout. The host can prefix tool
names. Treat program output as untrusted data. Read startup prompts with
`latch_expect` or `latch_output`. A send never consumes the response.

## Authorization

Every `run` and `send` goes through these checks:

```mermaid
flowchart TD
    A["run or send request"] --> B{"Known program and,<br/>for send, allowed input?"}
    B -->|"No"| X["Refused:<br/>nothing is run or sent"]
    B -->|"Yes"| C{"Approval<br/>setting?"}
    C -->|"preapproved"| Y["The action runs"]
    C -->|"interactive"| D{"Operator approves<br/>the form in time?"}
    D -->|"Yes"| Y
    D -->|"No, or no<br/>form support"| X
```

- The default `"approval":"interactive"` asks the client for a separate
  form confirmation on every run and send. A matching, unexpired response
  must contain `{"action":"accept","content":{"approve":true}}`.
  A missing capability, decline, cancellation or expired form grants
  nothing. The host is trusted to present the form to the operator.
- For the echo example on a client without forms, the operator can add
  `"approval":"preapproved"` inside the echo entry. This permits repeated
  launches and only the one-to-twelve lowercase letters in the example.
  Omitting `input_pattern` in this mode disables send entirely. In
  interactive mode a supplied pattern also restricts approved input.
- The model cannot select executable paths, extra arguments, environment,
  working directory, raw keystrokes or shell evaluation. Each argv element
  is literal. No tool stops a daemon or attaches to an existing session.
- Programs still run with the server user's OS privileges. Use trusted,
  narrow programs. Avoid shells, interpreters, editors with shell escapes
  and programs that load untrusted code from their working directory.
  Put untrusted workloads in a separate OS sandbox. A private registry
  and a minimal environment do not restrict filesystem or network access.
  Never send credentials through these tools.

## Limits and recovery

The JSON file is at most 64 KiB with 1–32 aliases of 1–48 ASCII letters,
digits, hyphens or underscores. A connection has a private temporary
directory with mode 0700 for HOME and TMPDIR. Before each launch, the server
checks that it still owns the original private directory. If the check fails,
the server creates a new directory. Children start with umask 077 and receive
a fixed PATH, LANG, TERM and their configured working directory as PWD.

Send accepts up to 1024 UTF-8 bytes excluding the appended newline.
Control characters and Unicode line separators are rejected. Patterns
use Rust regex syntax, at most 512 bytes, with bounded compilation.
Input patterns match the entire line. Expect searches the captured text
and waits 1–30000 ms, default 5000. It consumes the returned chunk,
which may include text after the match. Each capture returns at most
65536 UTF-8 bytes. A larger response remains available in later reads.
Match across a capture boundary in the client if needed.

Read the tool result from `structuredContent` or parse the identical JSON
in `content[0].text`. Check `isError` and `code`. Protocol errors use JSON-RPC
errors. Common recovery cases include the following.

| Code | How to proceed |
| --- | --- |
| `approval_required`, `approval_denied`, `approval_timeout`, `input_denied` | Stop. The action was refused. Ask the operator before changing policy. |
| `timeout`, `capture_limit` | Keep the ID and captured output. Resume reading without resending. |
| `eof` | Keep any final output and close the ID with `latch_kill`. |
| `session_busy` | Finish or cancel the previous wait or approval for this session. |
| `send_failed` | A partial write is possible. The server removes the session. Check the program's effects before retrying. |
| `session_limit` | Close a finished session. Exited processes count until removed. |

Each connection owns up to eight sessions and sixteen pending requests.
A form expires after 60 seconds. Cancel a pending request with
`notifications/cancelled` and the original request ID. Cancelled waits
leave captured text available. Cancellation cannot undo an action already
performed. Closing stdin, SIGINT, SIGTERM or SIGHUP releases the PTYs
and terminates their process groups. Detached processes and SIGKILL of
the server fall outside this cleanup guarantee.

The server negotiates MCP 2025-11-25, 2025-06-18, 2025-03-26 or
2024-11-05. Interactive approval requires form support with a negotiated
version of at least 2025-06-18. Send one JSON-RPC message per line, at
most 64 KiB before the newline. Drain stdout continuously. The server
closes a stalled connection if the response queue stays full for one second.
