"""A launcher that disappears before writing its PID must not strand an agent."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path

import pytest

from sandbox import Sandbox
from test_agents import invoke, managed


@pytest.mark.parametrize("marker", [".launch.pid", "latch.pid"])
def test_recover_empty_pid_after_interruption(marker):
    with managed("cold") as box:
        box.env["LATCH_AGENT"] = "cold"
        directory = Path(invoke(box, "--json", "doctor")["socket"]).parent
        for path in (directory.parent.parent, directory.parent, directory):
            path.mkdir(mode=0o700)
        (directory / marker).touch(mode=0o600)
        before = invoke(box, "--json", "doctor")
        assert before["ready"] and not before["running"]
        assert not (directory / marker).read_bytes()

        def start(_):
            return invoke(box, "--json", "run", "cat")["session_id"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = set(pool.map(start, range(4)))
        assert len(ids) == 4
        assert {r["id"] for r in invoke(box, "--json", "sessions")["sessions"]} == ids
        pid = (directory / "latch.pid").read_text()
        assert pid == (directory / ".launch.pid").read_text()
        assert (directory / "daemon.log").read_text().count("Rust daemon started") == 1
        assert invoke(box, "--json", "stop")["stopped"]
        assert not (directory / "latch.sock").exists()


def test_non_utf8_inherited_environment_does_not_disable_session_creation():
    with Sandbox(start=False) as box:
        box.env["SYNTHETIC"] = os.fsdecode(b"\xff")
        box.start()
        assert "error" in box.rpc("new", command="cat")
        assert box.rpc("list") == {"sessions": []}
        created = box.rpc("new", command="/bin/cat", env={"PATH": "/bin"})
        assert box.rpc("kill", session_id=created["session_id"]) == {"ok": True}
