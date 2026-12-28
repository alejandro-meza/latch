"""Opening programs in visible tmux panes."""

import re

import pytest

from harness import assert_clean_failure, eventually, path_without_tmux

PANES = "#{pane_id} #{window_id} #{pane_left} #{pane_top}"


@pytest.fixture
def desk(default_box):
    """A caller inside a window of its own tmux server."""
    box = default_box
    box.tmux(
        "-f", "/dev/null", "new-session", "-d", "-s", "desk", "-x", "160", "-y", "50"
    )
    place = "#{socket_path},#{pid},#{session_id}|#{pane_id}|#{window_id}"
    tmux, box.pane, box.window = box.tmux("display-message", "-p", place).split("|")
    box.env.update(TMUX=tmux.replace("$", ""), TMUX_PANE=box.pane)
    return box


def panes(box):
    rows = box.tmux("list-panes", "-a", "-F", PANES).splitlines()
    return {
        pane: (window, int(left), int(top))
        for pane, window, left, top in (row.split() for row in rows)
    }


def new_pane(box, before):
    created = set(panes(box)) - set(before)
    assert len(created) == 1, created
    return created.pop()


def assert_no_latch_runtime(box):
    """No daemon, no namespace and no dedicated tmux server."""
    assert not (box.home / ".latch-rs").exists()
    assert not (box.home / ".latch").exists()
    assert not list(box.home.rglob("latch-drive"))


def test_new_window(desk):
    before = panes(desk)
    elsewhere = desk.home / "elsewhere"
    elsewhere.mkdir()
    output = desk.ok("view", "sh -c 'pwd; cat'", cwd=elsewhere)
    pane = new_pane(desk, before)
    assert re.search(rf"{pane}\b", output)
    assert panes(desk)[pane][0] != desk.window
    name = desk.tmux("display-message", "-p", "-t", pane, "#{window_name}")
    assert name == "sh"
    eventually(
        lambda: str(elsewhere) in desk.tmux("capture-pane", "-p", "-t", pane),
        message="the program did not start in the caller's directory",
    )
    assert_no_latch_runtime(desk)


@pytest.mark.parametrize(
    "flags, side_by_side",
    [
        (["--split"], True),
        (["--split", "--vertical"], False),
        (["--split", "-v"], False),
    ],
)
def test_split(desk, flags, side_by_side):
    before = panes(desk)
    desk.ok("view", "cat", *flags)
    after = panes(desk)
    window, left, top = after[new_pane(desk, before)]
    old_window, old_left, old_top = after[desk.pane]
    assert window == old_window == desk.window
    assert (left != old_left, top != old_top) == (side_by_side, not side_by_side)
    assert_no_latch_runtime(desk)


def test_structured_reply(desk):
    before = panes(desk)
    reply = desk.json("view", "cat")
    assert reply == {
        "v": 1,
        "ok": True,
        "pane_id": new_pane(desk, before),
        "window_name": "cat",
        "command": "cat",
    }


@pytest.mark.parametrize("missing", ["program", "server"])
def test_tmux_unavailable(default_box, missing):
    if missing == "program":
        default_box.env["PATH"] = path_without_tmux(default_box)
    assert "tmux" in assert_clean_failure(default_box.run("view", "cat"))
    reply = default_box.json("view", "cat", code=1)
    assert reply["ok"] is False
    # The codes that other commands already document do not describe this failure.
    known = {"usage", "target", "context", "transport", "daemon", "not_found", "stop"}
    assert reply["code"] and reply["code"] not in known
    assert_no_latch_runtime(default_box)
    assert not default_box.processes()


def test_empty_command(desk):
    before = panes(desk)
    assert_clean_failure(desk.run("view", ""))
    assert panes(desk) == before
