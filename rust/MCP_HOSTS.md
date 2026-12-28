# Native MCP host verification

See [the live model trials](MCP_MODELS.md) for the subsequent model-driven checks.

## Ten-host verification · 2026-12-16

The [configurator](MCP_SETUP.md) wrote a disposable profile for each host.
All ten client paths discovered the seven native tools. Five also
completed the full PTY exercise. Each profile was restored after its
client exited. The release binary and both extracted x86-64 Linux packages
produced identical [recorded results](results/mcp-hosts.json).

| Installed host | Highest verified level | Client path and limits |
| --- | --- | --- |
| Claude Code 2.1.348 | Discovery | Project registration and SDK stream control messages with an explicit `.mcp.json`. No model turn. |
| Codex CLI 0.177.4 | All seven calls | Ephemeral app-server thread. The pilot declined an approval form and verified that the program never started. |
| Kimi Code 2.10.1 | Discovery | Opening a disposable ACP session loaded the generated profile. |
| Kilo 7.8.40 | Discovery | `kilo mcp list --pure` connected to the project server. The observer saw the seven-tool response. |
| OpenCode 2.4.5 | Discovery | A private ACP session activated the profile. The standalone MCP list was empty before session activation. |
| Cline 3.0.76 | All seven calls via SDK | The CLI recognized the enabled entry. ACP required authentication. The installed `@cline/sdk` 0.2.2 MCP manager read the same entry and ran the exercise. |
| Goose 1.62.0 | All seven calls | ACP extension list and call methods. The host rejected form elicitation outside a model turn and Latch denied the protected launch. |
| Pi 1.10.0 | All seven calls via runtime | CLI discovery followed by direct calls through the installed coding-agent MCP runtime. The client lacked form support. |
| Lumo 0.6.4 | All seven calls | Built-in offline mock issued explicit tool calls in one ACP session. The pilot granted each matching test call once. Latch separately denied the protected launch. |
| Antigravity 1.5.31 | Discovery | ACP startup negotiated 2025-11-25 and discovered the tools. Creating an ACP session required authentication. |

Discovery means the native server returned the exact seven tool names
during a real client connection. Calls means the host or its installed
runtime read the program's reply, checked denied operations, drained
output, closed an owned session and reaped another on disconnect. Each
full exercise produced 16 native tool responses including rejected calls.
This verifies the specified client paths. Human acceptance, model choice
and unattended model-driven use remain separate checks.

The test-only relay forwards stdio to the chosen Rust executable and
records protocol versions, tool names, response counts and error codes
inside a temporary directory. It never implements MCP tools itself.
The deployed registration calls the executable directly. Kimi and
Goose require provider settings even to open an ACP session. The pilot
uses unreachable loopback fixtures for those disposable sessions, including
an inert placeholder for Kimi and the Ollama provider interface for Goose.
No Ollama service is needed. Lumo uses its offline mock. The checks use
no personal credentials or remote model calls and never update the
operator's host profiles. Clients may run their own startup checks.

## Run the checks

Build the Rust binary and run the pilot from the repository root.

```sh
cargo build --release --locked --manifest-path rust/Cargo.toml
python3 -B rust/pilot/check_mcp_hosts.py
```

On Linux, put the desired clients and their runtime dependencies on
PATH. Cline and Pi need Node.js and the corresponding installed packages.
The pilot defaults to all ten clients and emits one JSON object per host.
Select individual clients with repeated `--host` flags. Use
`--pi-package /path/to/pi-coding-agent` if the Pi launcher does not
resolve to the package. Set `LATCH_PILOT_BINARY` to an extracted
executable to test a package. A missing required client, failed discovery,
unexpected tool result or incomplete restoration fails the run.

## Direct protocol checks

The original Codex and Pi pilot verified discovery, permission denials
and the PTY lifecycle in separate profiles before automated setup.

These checks passed with the release binary and both extracted Linux
x86-64 packages. The 17 direct protocol tests in
`rust/pilot/test_native_mcp.py` also exercise positive form responses,
cancellation, concurrent connections, process cleanup, partial writes,
a burst of 1,000 pings and a reader resuming after its deadline.
A separate timed check let a form expire after 60 seconds. A late
acceptance left the registry empty. In ten trials a 1 ms wait timed out
before a program replied after 6 ms. Each subsequent read saw the reply.
