"""Check visible panes from a caller that really runs inside a private tmux."""

from contextlib import contextmanager
import json
from pathlib import Path
import re
import shlex
import shutil
import time

import pytest

from sandbox import RUST, Sandbox


class Desk:
    """A user's tmux server with one session, whose shell pane is the caller."""

    def __init__(self, box):
        self.box = box
        self.work = box.home / "work #S dir;"
        self.work.mkdir()
        self.count = 0
        self.env = {k: v for k, v in box.env.items() if k != "LATCH_RS_SOCKET"}
        self.pane = self.tmux(
            *("new-session", "-d", "-s", "user", "-x", "160", "-y", "48"),
            *("-c", str(box.home), "-P", "-F", "#{pane_id}", "/bin/sh"),
        )

    def tmux(self, *args):
        # A separate config file keeps the host's /etc/tmux.conf out of the test.
        result = self.box.run("-f", "/dev/null", *args, client="tmux", env=self.env)
        assert result.returncode == 0, result.stderr
        return result.stdout.rstrip("\n")

    def fmt(self, target, form):
        return self.tmux("display-message", "-p", "-t", target, form)

    def view(self, *args, env=""):
        """Type the command in the caller's shell and collect its result."""
        self.count += 1
        out = self.box.home / f"out{self.count}"
        script = self.box.home / f"call{self.count}.sh"
        script.write_text(
            f"cd {shlex.quote(str(self.work))}\n"
            f"{env} {shlex.quote(str(RUST))} {shlex.join(args)} > {out} 2>&1\n"
            f"echo $? > {out}.tmp; mv {out}.tmp {out}.rc\n"
        )
        self.tmux("send-keys", "-t", self.pane, f"sh {script}", "Enter")
        status = wait_for(lambda: read(f"{out}.rc"))
        return int(status), out.read_text()

    def panes(self):
        return self.tmux("list-panes", "-a", "-F", "#{pane_id}").splitlines()


def read(path):
    path = Path(path)
    return path.read_text() if path.exists() else ""


def wait_for(probe, timeout=8):
    until = time.monotonic() + timeout
    while not (value := probe()):
        assert time.monotonic() < until, "timed out"
        time.sleep(0.03)
    return value


@contextmanager
def desk():
    with Sandbox(start=False) as box:
        try:
            yield Desk(box)
            # View never starts a daemon, a namespace or the dedicated server.
            assert not (box.home / ".latch").exists()
            assert not (box.home / ".latch-rs").exists()
            assert not list(box.home.glob("tmux-*/latch-drive"))
        finally:
            # The private TMUX_TMPDIR confines this to the server created above.
            box.run("kill-server", client="tmux")


def test_new_window_name_and_directory():
    with desk() as d:
        status, text = d.view("view", "sh -c 'pwd; cat'")
        assert status == 0, text
        pane = re.search(r"Pane (%\d+) — window: sh\n", text)[1]
        assert pane in d.panes() and pane != d.pane
        assert d.fmt(pane, "#{window_name}") == "sh"
        assert d.fmt(pane, "#{window_id}") != d.fmt(d.pane, "#{window_id}")
        wait_for(
            lambda: str(d.work) in d.tmux("capture-pane", "-p", "-t", pane).splitlines()
        )


@pytest.mark.parametrize("flags", [[], ["--vertical"], ["-v"]])
def test_split_geometry(flags):
    with desk() as d:
        status, text = d.view("--json", "view", "cat", "--split", *flags)
        assert status == 0, text
        pane = json.loads(text)["pane_id"]
        form = "#{window_id} #{pane_left} #{pane_top}"
        window, left, top = d.fmt(pane, form).split()
        assert window == d.fmt(d.pane, "#{window_id}")
        assert d.fmt(d.pane, form).split() == [window, "0", "0"]
        assert (int(left) > 0, int(top) > 0) == (
            (False, True) if flags else (True, False)
        )
        assert Path(d.fmt(pane, "#{pane_current_path}")) == d.work


def test_json_reply():
    with desk() as d:
        status, text = d.view("--json", "view", "cat")
        assert status == 0 and text.count("\n") == 1
        reply = json.loads(text)
        assert reply.pop("pane_id") in d.panes()
        assert reply == {"v": 1, "ok": True, "window_name": "cat", "command": "cat"}


def test_targets_the_caller_not_the_active_pane():
    with desk() as d:
        home = d.fmt(d.pane, "#{window_id}")
        d.tmux("new-window", "-t", "user:", "cat")
        d.tmux("split-window", "-t", "user:", "cat")
        d.tmux("new-session", "-d", "-s", "other", "cat")
        # tmux would otherwise prefer the session it used last.
        _, text = d.view("--json", "view", "cat", "--split")
        assert d.fmt(json.loads(text)["pane_id"], "#{window_id}") == home
        _, text = d.view("--json", "view", "cat")
        assert d.fmt(json.loads(text)["pane_id"], "#{session_name}") == "user"


def test_special_characters_stay_literal():
    with desk() as d:
        status, text = d.view("--json", "view", "./a#S; cat;")
        assert status == 0, text
        reply = json.loads(text)
        assert reply["command"] == "./a#S; cat;"
        assert reply["window_name"] == "./a#S;"
        pane = reply["pane_id"]
        assert d.fmt(pane, "#{window_name}") == "./a#S;"
        wait_for(lambda: d.fmt(pane, "#{pane_current_command}") == "cat")


def test_non_ascii_name_without_utf8_locale():
    with desk() as d:
        status, text = d.view("--json", "view", "./caf\u00e9; cat", env="LC_ALL=C")
        assert status == 0, text
        assert json.loads(text)["window_name"] == "./caf\u00e9;"


def test_empty_command_opens_nothing():
    with desk() as d:
        for command in ("", "  "):
            status, text = d.view("--json", "view", command)
            assert status == 1 and json.loads(text)["code"] == "usage"
        assert d.panes() == [d.pane]


def test_tmux_failure_is_reported():
    with desk() as d:
        for flags in ([], ["--split"]):
            status, text = d.view("--json", "view", "cat", *flags, env="TMUX_PANE=%999")
            reply = json.loads(text)
            assert status == 1 and reply["code"] == "view"
            assert "%999" in reply["message"]
        assert d.panes() == [d.pane]


def test_agent_selection():
    with desk() as d:
        status, text = d.view("--json", "--agent", "one", "view", "cat")
        assert status == 1 and json.loads(text)["code"] == "usage"
        assert d.panes() == [d.pane]
        status, text = d.view("view", "cat", env="LATCH_AGENT=one LATCH_RS_SOCKET=bad")
        assert status == 0, text


def test_refuses_the_dedicated_server():
    with desk() as d:
        socket = d.box.home / "tmux-0/latch-drive"
        status, text = d.view("--json", "view", "cat", env=f"TMUX={socket},1,0")
        assert status == 1 and json.loads(text)["code"] == "tmux_unavailable"
        assert d.panes() == [d.pane]


@pytest.mark.parametrize("installed", [True, False])
def test_tmux_unavailable(installed):
    with Sandbox(start=False) as box:
        assert shutil.which("tmux", path=box.env["PATH"])
        env = dict(box.env)
        if not installed:
            env["PATH"] = str(box.home)
        result = box.run("--json", "view", "cat", client=RUST, env=env)
        reply = json.loads(result.stdout)
        assert result.returncode == 1 and reply["ok"] is False
        assert reply["code"] == "tmux_unavailable" and "Fix:" in reply["message"]
        assert ("not installed" in reply["message"]) is not installed
        human = box.run("view", "cat", client=RUST, env=env)
        assert human.returncode == 1 and "Fix:" in human.stdout
        assert not (box.home / ".latch-rs").exists()
