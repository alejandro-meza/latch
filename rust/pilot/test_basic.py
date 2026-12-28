"""Check version, explicit targeting and session status."""

import re
import time
from sandbox import ROOT, Sandbox


def test_version_offline():
    with Sandbox(start=False) as s:
        env = s.env.copy()
        del env["LATCH_RS_SOCKET"]
        manifest = (ROOT / "rust/Cargo.toml").read_text()
        version = re.search(r'^version = "(.+)"', manifest, re.MULTILINE)[1]
        result = s.run("version", env=env)
        assert result.returncode == 0 and not result.stderr
        assert result.stdout == f"latch v{version}\n"
        assert not s.sock.exists()


def test_no_fallback():
    with Sandbox() as s:
        sid = re.search(r"Session ID: (\w+)", s.run("run", "cat").stdout)[1]
        for path in ("", ".latch/latch.sock", str(s.home / "missing")):
            env = {**s.env, "LATCH_RS_SOCKET": path}
            result = s.run("sessions", env=env)
            assert result.returncode == 1
            assert sid not in result.stdout and "Traceback" not in result.stderr
            assert "socket" in result.stdout or "daemon.log" in result.stdout
        assert not (s.home / ".latch-rs").exists()
        assert sid in s.run("sessions").stdout


def test_lists_alive_dead_adopted():
    with Sandbox() as s:

        def listing():
            result = s.run("sessions")
            assert result.returncode == 0 and not result.stderr
            return result.stdout

        assert "No active sessions." in listing()
        ids = []
        for cmd in ("cat", "true"):
            result = s.run("run", "--tmux", cmd)
            result.check_returncode()
            ids.append(re.search(r"Session ID: (\w+)", result.stdout)[1])
        until = time.monotonic() + 4
        while "dead" not in s.run("sessions").stdout:
            assert time.monotonic() < until
        for tag in ("tmux", "tmux, adopted"):
            if "adopted" in tag:
                s.daemon.kill()
                s.daemon.wait(timeout=3)
                s.start()
            text = listing()
            assert f"{ids[0]}  cat  alive  ({tag})" in text
            assert f"{ids[1]}  true  dead  ({tag})" in text
