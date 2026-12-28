"""Exercise the native stdio MCP server with disposable PTY programs."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import tempfile
import time

import pytest

from sandbox import RUST


PROTOCOL = "2025-06-18"
IO_TIMEOUT = 4
CAPTURE_LIMIT = 64 * 1024
LINE_PROGRAM = """\
import signal, sys
signal.alarm(20)
print('READY')
for line in sys.stdin:
    print('REPLY:' + line.rstrip('\\n'))
"""


class StdioClient:
    def __init__(self, proc, stderr):
        self.proc = proc
        self.stderr = stderr
        self.buffer = bytearray()
        self.next_id = 0
        os.set_blocking(proc.stdin.fileno(), False)

    def write(self, data):
        fd = self.proc.stdin.fileno()
        remaining = memoryview(data)
        deadline = time.monotonic() + IO_TIMEOUT
        while remaining:
            assert select.select([], [fd], [], max(0, deadline - time.monotonic()))[
                1
            ], "MCP server stopped reading stdin"
            remaining = remaining[os.write(fd, remaining) :]

    def send(self, **message):
        self.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")

    def receive(self):
        deadline = time.monotonic() + IO_TIMEOUT
        stdout = self.proc.stdout.fileno()
        while b"\n" not in self.buffer:
            assert select.select([stdout], [], [], max(0, deadline - time.monotonic()))[
                0
            ], "MCP server did not reply"
            data = os.read(stdout, 65536)
            if not data:
                self.stderr.seek(0)
                pytest.fail(
                    f"MCP stdout closed: {self.stderr.read().decode(errors='replace')}"
                )
            self.buffer.extend(data)
        line, _, self.buffer = self.buffer.partition(b"\n")
        message = json.loads(line)
        assert message["jsonrpc"] == "2.0", message
        return message

    def request(self, method, **params):
        self.next_id += 1
        request_id = f"client-{self.next_id}"
        self.send(id=request_id, method=method, params=params)
        return request_id

    def response(self, request_id):
        message = self.receive()
        assert message.get("id") == request_id, message
        return message

    def rpc(self, method, **params):
        return self.response(self.request(method, **params))

    def initialize(self, **capabilities):
        result = self.rpc(
            "initialize",
            protocolVersion=PROTOCOL,
            capabilities=capabilities,
            clientInfo={"name": "latch-pilot", "version": "1"},
        )["result"]
        assert result["protocolVersion"] == PROTOCOL
        self.send(method="notifications/initialized")

    def tool_request(self, name, **arguments):
        return self.request("tools/call", name=f"latch_{name}", arguments=arguments)

    def tool_response(self, request_id, *, reject=False):
        message = self.response(request_id)
        result = message["result"]
        assert result.get("isError", False) is reject, result
        payload = result["structuredContent"]
        assert result["content"][0]["type"] == "text"
        assert json.loads(result["content"][0]["text"]) == payload
        if reject:
            assert isinstance(payload["code"], str) and payload["code"], payload
        return payload

    def tool(self, name, *, reject=False, **arguments):
        return self.tool_response(self.tool_request(name, **arguments), reject=reject)

    def launch(self, program="echo"):
        session_id = self.tool("run", program=program)["session_id"]
        assert isinstance(session_id, str) and session_id
        return session_id

    def approval_request(self):
        message = self.receive()
        assert message["method"] == "elicitation/create", message
        schema = message["params"]["requestedSchema"]
        assert schema["properties"]["approve"]["type"] == "boolean"
        return message["id"]

    def cancel(self, request_id):
        self.send(method="notifications/cancelled", params={"requestId": request_id})


@pytest.fixture
def mcp(tmp_path):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    env = {
        "HOME": str(private),
        "TMPDIR": str(private),
        "TMUX_TMPDIR": str(private),
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LATCH_RS_SOCKET": str(private / "unused.sock"),
        "LATCH_PILOT_SECRET": "synthetic-secret",
    }

    with ExitStack() as stack:

        def start(programs, *, relative_config=False, umask=-1):
            config = private / "programs.json"
            config.write_text(json.dumps({"programs": programs}))
            stderr = stack.enter_context(tempfile.TemporaryFile(dir=private))
            proc = stack.enter_context(
                subprocess.Popen(
                    [
                        RUST,
                        "mcp",
                        "--config",
                        config.name if relative_config else config,
                    ],
                    cwd=private,
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=stderr,
                    bufsize=0,
                    umask=umask,
                )
            )

            def stop():
                proc.stdin.close()
                try:
                    proc.wait(timeout=IO_TIMEOUT)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=IO_TIMEOUT)
                    pytest.fail("MCP server did not exit after stdin closed")

            stack.callback(stop)
            return StdioClient(proc, stderr)

        yield start


def program(cwd, script=LINE_PROGRAM, *args, **settings):
    return {
        "argv": [sys.executable, "-u", "-c", script, *args],
        "cwd": str(cwd),
        **settings,
    }


def test_stdio_lifecycle_and_malformed_frames(mcp, tmp_path):
    client = mcp({"echo": program(tmp_path, approval="preapproved")})
    frames = [
        b"{\n",
        b"[1,2]\n",
        b'{"jsonrpc":"1.0","id":1,"method":"ping"}\n',
        b'{"jsonrpc":"2.0","id":2,"method":"ping"}' + b" " * CAPTURE_LIMIT + b"\n",
    ]
    for frame in frames:
        client.write(frame)
        assert "error" in client.receive()

    assert "error" in client.rpc("tools/list")
    client.initialize()
    assert client.rpc("ping")["result"] == {}
    tools = client.rpc("tools/list")["result"]["tools"]
    assert sorted(tool["name"] for tool in tools) == [
        "latch_doctor",
        "latch_expect",
        "latch_kill",
        "latch_output",
        "latch_run",
        "latch_send",
        "latch_sessions",
    ]
    assert all(tool["inputSchema"]["type"] == "object" for tool in tools)
    assert client.tool("doctor")["programs"] == ["echo"]
    assert "error" in client.rpc("unknown/method")
    assert "error" in client.rpc("tools/call", name="latch_stop", arguments={})
    client.send(
        method="tools/call",
        params={"name": "latch_run", "arguments": {"program": "echo"}},
    )
    assert client.tool("sessions")["sessions"] == []


@pytest.mark.parametrize("umask", [0o022, 0o777])
def test_launch_uses_literal_argv_private_environment_and_configured_cwd(mcp, tmp_path, umask):
    cwd = tmp_path / "work with spaces"
    cwd.mkdir()
    literal = 'one two; "three" $(printf four)'
    script = """\
import json, os, signal, sys, time
signal.alarm(20)
while not os.path.exists('release'):
    time.sleep(0.01)
open('created', 'w').close()
print(json.dumps({
    'cwd': os.getcwd(), 'argv': sys.argv[1:],
    'tty': [os.isatty(fd) for fd in (0, 1, 2)],
    'home': os.getenv('HOME'), 'tmp': os.getenv('TMPDIR'),
    'secret': os.getenv('LATCH_PILOT_SECRET'), 'socket': os.getenv('LATCH_RS_SOCKET'),
}))
"""
    client = mcp({"report": program(cwd, script, literal, approval="preapproved")}, umask=umask)
    client.initialize()
    for arguments in (
        {"program": "unknown"},
        {"program": "report", "argv": ["/usr/bin/false"]},
        {"program": "report", "command": "/usr/bin/false"},
        {"program": "report", "cwd": str(tmp_path)},
        {"program": "report", "env": {"LATCH_PILOT_SECRET": "injected"}},
    ):
        client.tool("run", reject=True, **arguments)
    assert client.tool("sessions")["sessions"] == []

    sid = client.launch("report")
    (cwd / "release").touch()
    result = client.tool("expect", session_id=sid, pattern=r"\}", timeout_ms=2000)
    report = json.loads(result["output"])
    assert report["argv"] == [literal]
    assert report["cwd"] == str(cwd)
    assert report["tty"] == [True, True, True]
    assert report["secret"] is None and report["socket"] is None
    assert (cwd / "created").stat().st_mode & 0o777 == 0o600
    for directory in (report["home"], report["tmp"]):
        assert Path(directory).is_absolute()
        assert Path(directory) != tmp_path / "private"
        assert Path(directory).stat().st_mode & 0o777 == 0o700
    client.proc.stdin.close()
    assert client.proc.wait(timeout=IO_TIMEOUT) == 0
    assert all(not Path(report[key]).exists() for key in ("home", "tmp"))


@pytest.mark.parametrize("change", ["directory", "symlink", "mode"])
def test_launch_renews_a_changed_private_home(mcp, tmp_path, change):
    script = "import os, sys; print(os.environ['HOME']); sys.stdin.readline()"
    client = mcp({"report": program(tmp_path, script, approval="preapproved")})
    client.initialize()

    def launch_home():
        result = client.tool(
            "expect",
            session_id=client.launch("report"),
            pattern=r"/tmp/latch-mcp-[0-9a-f]{32}\r?\n",
            timeout_ms=2000,
        )
        return Path(result["output"].strip())

    home = launch_home()
    saved = home.with_suffix(".original")
    try:
        if change == "mode":
            home.chmod(0o750)
        else:
            home.rename(saved)
            if change == "directory":
                home.mkdir(mode=0o700)
            else:
                home.symlink_to(saved, target_is_directory=True)
        changed = home.lstat()

        renewed = launch_home()
        assert renewed != home
        assert renewed.stat().st_mode & 0o777 == 0o700
        assert launch_home() == renewed

        client.proc.stdin.close()
        assert client.proc.wait(timeout=IO_TIMEOUT) == 0
        assert not renewed.exists()
        assert home.lstat() == changed
    finally:
        if home.is_symlink():
            home.unlink()
        elif home.is_dir():
            home.rmdir()
        if saved.is_dir():
            saved.rmdir()


@pytest.mark.parametrize("case", ["config", "argv", "cwd"])
def test_config_rejects_relative_paths(mcp, tmp_path, case):
    entry = program(tmp_path, approval="preapproved")
    if case == "argv":
        entry["argv"][0] = "python3"
    if case == "cwd":
        entry["cwd"] = "."
    client = mcp({"echo": entry}, relative_config=case == "config")
    assert client.proc.wait(timeout=IO_TIMEOUT) != 0
    assert client.proc.stdout.read() == b""


def test_preapproved_send_requires_a_complete_bounded_line(mcp, tmp_path):
    client = mcp(
        {
            "echo": program(
                tmp_path, approval="preapproved", input_pattern="[a-z]{1,12}"
            ),
            "bounded": program(
                tmp_path, approval="preapproved", input_pattern="(?s).+"
            ),
            "readonly": program(tmp_path, approval="preapproved"),
        }
    )
    client.initialize(elicitation={"form": {}})
    sid = client.launch()
    bounded = client.launch("bounded")
    readonly = client.launch("readonly")
    for owner, text in (
        (sid, "Ahello"),
        (sid, "hello1"),
        (sid, "abcdefghijklm"),
        (bounded, "first\nsecond"),
        (bounded, "bad\rline"),
        (bounded, "bad\tline"),
        (bounded, "bad\x1bline"),
        (bounded, "bad\x7fline"),
        (bounded, "bad\x00line"),
        (bounded, "bad\u2028line"),
        (bounded, "a" * 1025),
        (bounded, "é" * 513),
        (readonly, "hello"),
    ):
        client.tool("send", reject=True, session_id=owner, text=text)
    client.tool("send", reject=True, session_id=sid, text="hello", enter=False)

    for owner, text in ((sid, "hello"), (bounded, "é" * 512)):
        client.tool("send", session_id=owner, text=text)
        result = client.tool(
            "expect", session_id=owner, pattern=r"REPLY:[^\r\n]+\r?\n", timeout_ms=2000
        )
        assert result["output"].splitlines() == ["READY", "REPLY:" + text]
        assert client.tool("output", session_id=owner)["output"] == ""

    literal = r"literal\x03"
    client.tool("send", session_id=bounded, text=literal)
    result = client.tool(
        "expect", session_id=bounded, pattern=r"REPLY:[^\r\n]+\r?\n", timeout_ms=2000
    )
    assert result["output"].splitlines() == ["REPLY:" + literal]


def test_interactive_requires_support_and_fresh_positive_approval(mcp, tmp_path):
    programs = {"echo": program(tmp_path)}
    unsupported = mcp(programs)
    unsupported.initialize()
    unsupported.tool("run", reject=True, program="echo")
    assert unsupported.tool("sessions")["sessions"] == []

    client = mcp(programs)
    client.initialize(elicitation={"form": {}})
    positive = {"action": "accept", "content": {"approve": True}}
    for denial in (
        {"action": "decline"},
        {"action": "cancel"},
        {"action": "accept", "content": {"approve": False}},
    ):
        request_id = client.tool_request("run", program="echo")
        approval_id = client.approval_request()
        client.send(id="unrelated-approval-id", result=positive)
        client.send(id=approval_id, result=denial)
        client.tool_response(request_id, reject=True)
        assert client.tool("sessions")["sessions"] == []

    request_id = client.tool_request("run", program="echo")
    approval_id = client.approval_request()
    client.cancel(request_id)
    notice = client.receive()
    assert notice["method"] == "notifications/cancelled"
    assert notice["params"]["requestId"] == approval_id
    client.send(id=approval_id, result=positive)
    assert client.tool("sessions")["sessions"] == []

    request_id = client.tool_request("run", program="echo")
    client.send(id=client.approval_request(), result=positive)
    sid = client.tool_response(request_id)["session_id"]
    request_id = client.tool_request("send", session_id=sid, text="declined")
    client.send(id=client.approval_request(), result={"action": "decline"})
    client.tool_response(request_id, reject=True)
    request_id = client.tool_request("send", session_id=sid, text="accepted")
    client.send(id=client.approval_request(), result=positive)
    client.tool_response(request_id)
    result = client.tool(
        "expect", session_id=sid, pattern="REPLY:accepted", timeout_ms=2000
    )
    assert result["output"].splitlines() == ["READY", "REPLY:accepted"]


def test_expect_timeout_drains_partial_output_and_preserves_session(mcp, tmp_path):
    client = mcp(
        {"echo": program(tmp_path, approval="preapproved", input_pattern="[a-z]+")}
    )
    client.initialize()
    sid = client.launch()
    for timeout in (0, 30001):
        client.tool(
            "expect", reject=True, session_id=sid, pattern="READY", timeout_ms=timeout
        )
    client.tool("expect", reject=True, session_id=sid, pattern="[", timeout_ms=2000)
    timeout = client.tool(
        "expect", reject=True, session_id=sid, pattern="NEVER", timeout_ms=1000
    )
    assert timeout["code"] == "timeout" and timeout["session_id"] == sid
    assert timeout["output"].splitlines() == ["READY"]
    assert client.tool("output", session_id=sid)["output"] == ""
    client.tool("send", session_id=sid, text="next")
    result = client.tool(
        "expect", session_id=sid, pattern="REPLY:next", timeout_ms=2000
    )
    assert result["output"].splitlines() == ["REPLY:next"]


def test_expect_cancellation_keeps_pending_output(mcp, tmp_path):
    script = """\
from pathlib import Path
import signal, sys
signal.alarm(20)
sys.stdin.readline()
print('PENDING')
Path('written').touch()
sys.stdin.readline()
"""
    client = mcp(
        {
            "echo": program(
                tmp_path, script, approval="preapproved", input_pattern="[a-z]+"
            )
        }
    )
    client.initialize()
    sid = client.launch()
    client.tool("send", session_id=sid, text="pending")
    deadline = time.monotonic() + IO_TIMEOUT
    while not (tmp_path / "written").exists():
        assert time.monotonic() < deadline, "PTY program did not write its marker"
        time.sleep(0.01)

    request_id = client.tool_request(
        "expect", session_id=sid, pattern="NEVER", timeout_ms=3000
    )
    assert client.rpc("ping")["result"] == {}
    client.tool("output", reject=True, session_id=sid)
    client.cancel(request_id)
    assert client.tool("output", session_id=sid)["output"].splitlines() == ["PENDING"]
    assert client.tool("output", session_id=sid)["output"] == ""


def test_capture_limit_keeps_remaining_output_and_eof(mcp, tmp_path):
    # The byte limit falls inside a UTF-8 character.
    expected = "☕" * 23000 + "END"
    burst = "import sys; sys.stdout.write('☕' * 23000 + 'END')"
    client = mcp({"burst": program(tmp_path, burst, approval="preapproved")})
    client.initialize()
    sid = client.launch("burst")
    result = client.tool(
        "expect", reject=True, session_id=sid, pattern="NEVER", timeout_ms=2000
    )
    assert result["code"] == "capture_limit" and result["session_id"] == sid
    assert 0 < len(result["output"].encode()) <= CAPTURE_LIMIT
    tail = client.tool(
        "expect", reject=True, session_id=sid, pattern="NEVER", timeout_ms=2000
    )
    assert tail["code"] == "eof" and tail["session_id"] == sid
    assert result["output"] + tail["output"] == expected


def test_sessions_have_connection_local_ownership_and_capacity(mcp, tmp_path):
    programs = {
        "echo": program(tmp_path, approval="preapproved", input_pattern="[a-z]+")
    }
    owner = mcp(programs)
    stranger = mcp(programs)
    owner.initialize()
    stranger.initialize()
    ids = {owner.launch() for _ in range(8)}
    assert len(ids) == 8
    listed = owner.tool("sessions")["sessions"]
    assert {s["session_id"] for s in listed} == ids
    assert all(s["program"] == "echo" and s["alive"] is True for s in listed)
    owner.tool("run", reject=True, program="echo")

    assert stranger.tool("sessions")["sessions"] == []
    sid = next(iter(ids))
    for operation, arguments in (
        ("send", {"text": "unowned"}),
        ("expect", {"pattern": "READY", "timeout_ms": 2000}),
        ("output", {}),
        ("kill", {}),
    ):
        stranger.tool(operation, reject=True, session_id=sid, **arguments)
    stranger_id = stranger.launch()
    assert stranger_id not in ids
    owner.tool("expect", session_id=sid, pattern="READY", timeout_ms=2000)
    owner.tool("kill", session_id=sid)
    replacement = owner.launch()
    listed = owner.tool("sessions")["sessions"]
    assert {s["session_id"] for s in listed} == (ids - {sid}) | {replacement}
    assert [s["session_id"] for s in stranger.tool("sessions")["sessions"]] == [
        stranger_id
    ]


@pytest.mark.parametrize(
    "shutdown", [None, signal.SIGINT, signal.SIGTERM], ids=["eof", "sigint", "sigterm"]
)
def test_shutdown_terminates_the_owned_process_group(mcp, tmp_path, shutdown):
    script = """\
import os, signal, subprocess, sys, time
signal.alarm(20)
descendant = '''
import signal, time
signal.signal(signal.SIGHUP, signal.SIG_IGN)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
print('READY', flush=True)
time.sleep(20)
'''
child = subprocess.Popen([sys.executable, '-c', descendant], stdout=subprocess.PIPE)
assert child.stdout.readline() == b'READY\\n'
print(f'PROCESSES: {os.getpid()} {child.pid}')
time.sleep(20)
"""
    client = mcp({"processes": program(tmp_path, script, approval="preapproved")})
    client.initialize()
    sid = client.launch("processes")
    result = client.tool(
        "expect", session_id=sid, pattern=r"PROCESSES: \d+ \d+\r?\n", timeout_ms=2000
    )
    owner_pid, child_pid = map(
        int, re.search(r"PROCESSES: (\d+) (\d+)", result["output"]).groups()
    )
    with ExitStack() as stack:
        descriptors = []
        for pid in (owner_pid, child_pid):
            fd = os.pidfd_open(pid)
            descriptors.append(fd)
            stack.callback(os.close, fd)
        client.tool_request("expect", session_id=sid, pattern="NEVER", timeout_ms=30000)
        assert client.rpc("ping")["result"] == {}
        if shutdown is None:
            client.proc.stdin.close()
        else:
            client.proc.send_signal(shutdown)
        try:
            client.proc.wait(timeout=IO_TIMEOUT)
            for fd in descriptors:
                assert select.select([fd], [], [], IO_TIMEOUT)[0], (
                    "PTY process survived shutdown"
                )
        finally:
            for fd in descriptors:
                if not select.select([fd], [], [], 0)[0]:
                    signal.pidfd_send_signal(fd, signal.SIGKILL)


def test_pipelined_requests_survive_transient_output_backpressure(mcp, tmp_path):
    client = mcp({"echo": program(tmp_path)})
    client.initialize()
    messages = b"".join(
        (json.dumps({"jsonrpc": "2.0", "id": i, "method": "ping"}) + "\n").encode()
        for i in range(1000)
    )
    data, _ = client.proc.communicate(messages, timeout=IO_TIMEOUT)
    assert client.proc.returncode == 0
    assert [json.loads(line)["id"] for line in data.splitlines()] == list(range(1000))


def test_overdue_wait_leaves_late_output_for_the_next_reader(mcp, tmp_path):
    # Pause only this server while its PTY publishes a marker after the deadline.
    script = """\
import signal, time
from pathlib import Path
signal.alarm(20)
print("READY")
while not Path("release").exists():
    time.sleep(0.001)
print("LATE")
Path("written").touch()
time.sleep(10)
"""
    client = mcp({"late": program(tmp_path, script, approval="preapproved")})
    client.initialize()
    sid = client.launch("late")
    client.tool("expect", session_id=sid, pattern="READY")
    rid = client.tool_request("expect", session_id=sid, pattern="LATE", timeout_ms=150)
    assert client.rpc("ping")["result"] == {}
    client.proc.send_signal(signal.SIGSTOP)
    try:
        time.sleep(0.2)
        (tmp_path / "release").touch()
        deadline = time.monotonic() + IO_TIMEOUT
        while not (tmp_path / "written").exists():
            assert time.monotonic() < deadline
            time.sleep(0.005)
    finally:
        client.proc.send_signal(signal.SIGCONT)
    result = client.tool_response(rid, reject=True)
    assert result["code"] == "timeout" and result["output"] == ""
    assert client.tool("output", session_id=sid)["output"].splitlines() == ["LATE"]


def test_partial_send_cannot_be_followed_by_another_line(mcp, tmp_path):
    # A child that never reads eventually fills the PTY input queue.
    client = mcp(
        {
            "blocked": program(
                tmp_path,
                "import time; time.sleep(20)",
                approval="preapproved",
                input_pattern="x+",
            )
        }
    )
    client.initialize()
    sid = client.launch("blocked")
    for _ in range(128):
        rid = client.tool_request("send", session_id=sid, text="x" * 1024)
        result = client.response(rid)["result"]
        if result["isError"]:
            assert result["structuredContent"]["code"] == "send_failed"
            break
    else:
        pytest.fail("PTY input did not reach backpressure")
    assert client.tool("sessions")["sessions"] == []
    client.tool("send", session_id=sid, text="x", reject=True)
