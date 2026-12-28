"""Drive the MCP manager exported by Cline's installed SDK."""

from pathlib import Path
import re
import shutil


SDK_CALLER = """\
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

const [cli, profile, serverName] = process.argv.slice(2);
const sdk = import.meta.resolve("@cline/sdk", pathToFileURL(cli).href);
const { InMemoryMcpManager, createDefaultMcpServerClientFactory,
    resolveMcpServerRegistrations } = await import(sdk);
const entries = resolveMcpServerRegistrations({ filePath: profile });
const [entry] = entries;
if (entries.length !== 1 || entry.name !== serverName || entry.disabled ||
    entry.transport.type !== "stdio") {
    throw new Error("Expected only the disposable Cline stdio registration");
}

const manager = new InMemoryMcpManager({
    clientFactory: createDefaultMcpServerClientFactory({ settingsPath: profile }),
});
try {
    await manager.registerServer(entry);
    for await (const line of createInterface({ input: process.stdin })) {
        const { id, method, params } = JSON.parse(line);
        let result;
        if (method === "list") {
            result = (await manager.listTools(serverName)).map(tool => tool.name);
        } else if (method === "call") {
            result = await manager.callTool({ serverName, ...params });
        } else {
            throw new Error(`Unexpected pilot method ${method}`);
        }
        console.log(JSON.stringify({ id, result }));
    }
} finally {
    await manager.dispose();
}
"""


def via_sdk(executable, workspace, env, profile):
    from check_mcp_hosts import (
        SERVER,
        TOOLS,
        assert_reaped,
        exercise,
        host_stream,
        require,
    )

    launcher = Path(executable).resolve()
    with launcher.open("rb") as binary:
        header = binary.read(4096).decode(errors="replace")
    shim = re.search(r"^# cmd-shim-target=(.+)$", header, re.MULTILINE)
    cli = Path(shim[1]).resolve() if shim else launcher
    node = shutil.which("node", path=env["PATH"])
    require(node is not None, "Node.js is required by the installed Cline SDK")
    script = workspace / "cline-sdk-caller.mjs"
    script.write_text(SDK_CALLER)
    command = [node, "--experimental-import-meta-resolve", script, cli, profile, SERVER]
    with host_stream(command, workspace, env) as rpc:
        names = rpc.request("list")
        require(set(names) == TOOLS, f"Unexpected Cline SDK tool list: {names}")

        def call(tool, arguments):
            return rpc.request("call", toolName=tool, arguments=arguments)

        pid = exercise(call, workspace, "approval_required")
    assert_reaped(pid)
    return {
        "evidence": "calls",
        "detail": (
            "The installed Cline SDK's public MCP manager loaded the generated "
            "profile and exercised all seven tools, including permission checks "
            "and PTY cleanup. The CLI's ACP session requires authentication."
        ),
    }
