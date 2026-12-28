"""The interactive panel and how the CLI opens it."""

import os
import re
import shutil
import signal
import time

import pytest

from harness import BINARY, Screen, assert_clean_failure, eventually, running

SKILL = ".claude/skills/latch/SKILL.md"
AGENT_VARIABLES = [
    "CLAUDECODE",
    "CLAUDE_CODE_CHILD_SESSION",
    "CODEX_TOOL_CALL_ID",
    "CODEX_THREAD_ID",
    "KILO_PID",
    "AI_AGENT",
]


def files(root):
    """Files of the home, without the socket of the emulated terminal."""
    return {path for path in root.rglob("*") if "tmux-" not in str(path)}


@pytest.fixture
def project(default_box):
    root = default_box.home / "demo"
    (root / ".git").mkdir(parents=True)
    return root


@pytest.fixture
def old_binary(default_box):
    """Another build of latch, as an update leaves it."""
    path = default_box.home / "old-latch"
    shutil.copy(BINARY, path)
    return path


def ready(box, **options):
    """Open the panel with the skill installed and wait for it."""
    if not (box.home / SKILL).exists():
        box.ok("skill", "install", "claude", "--user")
    screen = Screen(box, **options)
    screen.see("Exit")
    return screen


# Opening it only for a person


def test_opens_in_a_terminal(default_box):
    Screen(default_box).see("ALMOST READY", "What do you want to do?")


@pytest.mark.parametrize(
    "variable",
    [{"TERM": "dumb"}, {"TERM": None}, {"LATCH_NO_MENU": "1"}]
    + [{name: "1"} for name in AGENT_VARIABLES],
    ids=str,
)
def test_an_agent_gets_the_help(default_box, variable):
    with default_box.terminal(env=variable) as terminal:
        assert terminal.wait() == 0
        assert "Usage: latch-rs" in terminal.read()


def test_without_a_terminal_prints_the_help(default_box):
    assert "Usage: latch-rs" in default_box.ok()


# Status


def test_status_counts_the_sessions_of_every_namespace(default_box):
    default_box.start("cat")
    default_box.start("cat", env={"LATCH_AGENT": "other"})
    ready(default_box).see("● READY", "2 sessions running", "Skill: Claude Code")


def test_status_names_what_needs_attention(default_box, old_binary):
    default_box.ok("run", "cat", binary=old_binary)
    screen = ready(default_box)
    screen.see("▲ RESTART NEEDED", "A service runs another version.")
    assert re.search(r"Background service +restart needed", screen.text())


def test_status_without_tmux(default_box):
    # The emulated terminal needs tmux, but the panel looks for it in its PATH.
    default_box.env["PATH"] = str(default_box.home)
    default_box.ok("skill", "install", "claude", "--user")
    with default_box.terminal() as terminal:
        terminal.see("LIMITED")


def test_first_use_offers_the_skill_and_creates_nothing(default_box):
    before = files(default_box.home)
    screen = Screen(default_box)
    screen.see("○ ALMOST READY")
    assert screen.cursor().startswith("Skill for agents")
    time.sleep(2.5)  # Include a read in the background.
    assert files(default_box.home) == before
    assert default_box.daemon_pid() is None


def test_changes_appear_without_moving_the_cursor(default_box):
    screen = ready(default_box)
    screen.press("Down", "Down")
    eventually(lambda: screen.cursor().startswith("Background service"))
    session = default_box.start("cat")
    screen.see("1 session running")
    assert screen.cursor().startswith("Background service")
    default_box.ok("kill", session)
    screen.see("No sessions running")


def test_a_daemon_that_hangs_does_not_stop_the_keys(default_box):
    default_box.start("cat")
    pid = default_box.daemon_pid()
    assert pid in default_box.processes()
    os.kill(pid, signal.SIGSTOP)
    try:
        screen = ready(default_box)
        screen.see("not responding")
        screen.press("Down")
        eventually(lambda: screen.cursor().startswith("Skill"), 1)
    finally:
        os.kill(pid, signal.SIGCONT)


# Actions


def test_a_failed_command_shows_its_message(default_box):
    (default_box.home / ".claude").write_text("not a folder\n")
    screen = Screen(default_box)
    screen.see("PROBLEM")
    (default_box.home / ".claude").unlink()
    screen.see("ALMOST READY")
    screen.choose("Skill")
    screen.see("Claude Code")
    (default_box.home / ".claude").mkdir(mode=0o500)
    screen.press("Enter")
    screen.see("✕ This command failed: latch skill install claude --user", "denied")
    screen.see("○ not installed")


def test_keys_typed_during_a_command_choose_nothing(default_box):
    session = default_box.start("cat")
    pid = default_box.daemon_pid()
    screen = ready(default_box)
    screen.choose("Sessions")
    screen.choose("cat")
    screen.choose("Close the session")
    screen.see("Cancel")
    screen.press("Down")
    os.kill(pid, signal.SIGSTOP)
    try:
        screen.press("Enter")
        screen.see("Working")
        # Without the discard these would leave the panel.
        screen.press("Escape", "Escape", "Escape")
    finally:
        os.kill(pid, signal.SIGCONT)
    screen.see(f"Session {session} is closed", "Choose a session")


# Skill


def test_install_for_every_project(default_box, project):
    screen = Screen(default_box, cwd=project)
    screen.see("ALMOST READY")
    screen.press("Enter")
    screen.see("All my projects", "This project: ~/demo")
    screen.press("Enter")
    screen.see(f"~/{SKILL}", "✓ installed")
    assert (default_box.home / SKILL).exists()
    assert not (project / SKILL).exists()


def test_install_in_this_project(default_box, project):
    screen = Screen(default_box, cwd=project)
    screen.see("ALMOST READY")
    screen.press("Enter")
    screen.see("This project: ~/demo")
    screen.press("Down", "Down", "Enter")
    screen.see("✓ installed", "~/demo/.claude")
    assert (project / SKILL).exists()
    assert not (default_box.home / SKILL).exists()


def test_panel_uses_original_project_path(default_box):
    project = default_box.home / os.fsdecode(b"demo-\xff")
    lookalike = default_box.home / "demo-\ufffd"
    (project / ".git").mkdir(parents=True)
    lookalike.mkdir()
    screen = Screen(default_box, cwd=project)
    screen.see("ALMOST READY")
    screen.press("Enter")
    screen.see("This project: ~/demo-\ufffd")
    screen.press("Down", "Down", "Enter")
    screen.see("✓ installed")
    assert (project / SKILL).exists()
    assert not (lookalike / SKILL).exists()


def test_choose_another_project(default_box):
    other = default_box.home / "a folder"
    other.mkdir()
    screen = ready(default_box)
    screen.choose("Skill")
    screen.choose("Choose another project")
    screen.see("Folder:")
    screen.write("~/nope")
    screen.press("Enter")
    screen.see("Choose an existing folder")
    screen.press("C-u")
    screen.write("~/a folder")
    screen.press("Enter")
    screen.see("This project: ~/a folder")
    # Down to the first copy of the project.
    screen.press("Home", "Down", "Down", "Enter")
    screen.see("✓ Installed for Claude Code")
    assert (other / SKILL).exists()


def test_an_edited_copy_needs_a_confirmation(default_box):
    default_box.ok("skill", "install", "claude", "--user")
    copy = default_box.home / SKILL
    copy.write_text("mine\n")
    screen = ready(default_box)
    screen.choose("Skill")
    screen.see("▲ edited")
    screen.choose("Claude Code")
    screen.choose("Replace it")
    screen.see("will be lost")
    screen.press("Enter")  # The cursor starts on cancel.
    screen.see("Remove it")
    assert copy.read_text() == "mine\n"
    screen.choose("Replace it")
    screen.see("Cancel")
    screen.press("Down", "Enter")
    screen.see("✓ installed")
    assert copy.read_text() != "mine\n"


def test_remove_the_skill(default_box):
    screen = ready(default_box)
    screen.choose("Skill")
    screen.choose("Claude Code")
    screen.choose("Remove it")
    screen.see("Removed for Claude Code")
    assert not (default_box.home / SKILL).exists()


# Sessions


def test_join_a_session_and_come_back(default_box):
    session = default_box.start("cat", "--tmux", env={"LATCH_AGENT": "other"})
    screen = ready(default_box)
    screen.choose("Sessions")
    screen.choose("cat")
    screen.choose("Join and type")
    screen.see(f"latch {session}")
    screen.write("typed by hand")
    screen.press("Enter", "C-]")
    screen.see("You left the session")
    output = default_box.ok(
        "output", session, "--screen", env={"LATCH_AGENT": "other"}
    )
    assert "typed by hand" in output


def test_only_watch_a_session(default_box):
    session = default_box.start("cat", "--tmux")
    screen = ready(default_box)
    screen.choose("Sessions")
    screen.choose("cat")
    screen.choose("Only watch")
    screen.see("read-only")
    screen.write("ignored")
    screen.press("C-]")
    screen.see("You left the session")
    assert "ignored" not in default_box.ok("output", session, "--screen")


def test_a_pty_session_can_only_be_closed(default_box):
    default_box.start("cat")
    screen = ready(default_box)
    screen.choose("Sessions")
    screen.choose("cat")
    text = screen.see("It cannot be opened here", "Close the session")
    assert "Join" not in text and "watch" not in text


def test_closing_a_session_needs_a_confirmation(default_box):
    session = default_box.start("cat")
    screen = ready(default_box)
    screen.choose("Sessions")
    screen.choose("cat")
    screen.choose("Close the session")
    screen.see("An agent may still be using it")
    assert screen.cursor() == "Cancel"
    screen.press("Enter")
    screen.see("Back")
    assert session in default_box.sessions()
    screen.choose("Close the session")
    screen.see("Cancel")
    screen.press("Down", "Enter")
    screen.see(f"Session {session} is closed")
    assert not default_box.sessions()


def test_a_session_that_is_gone(default_box):
    session = default_box.start("cat")
    screen = ready(default_box)
    screen.choose("Sessions")
    screen.choose("cat")
    screen.see("Close the session")
    default_box.ok("kill", session)
    screen.see(f"Session {session} is no longer open", "There are no sessions")


# Service


def test_stopping_a_service_tells_how_many_sessions_close(default_box):
    default_box.start("cat")
    default_box.start("cat")
    daemon = default_box.daemon_pid()
    screen = ready(default_box)
    screen.choose("Background service")
    screen.choose("default")
    screen.see("2 sessions will be closed")
    screen.press("Enter")
    screen.see("Choose one to stop it")
    assert running(daemon)
    screen.choose("default")
    screen.see("Cancel")
    screen.press("Down", "Enter")
    screen.see("The service default is stopped", "It is not running now")
    assert not running(daemon)


def test_a_service_from_another_version(default_box, old_binary):
    default_box.ok("run", "cat", binary=old_binary)
    screen = ready(default_box)
    screen.choose("Background service")
    screen.see("restart needed", "Stop it, and the next command starts the")


def test_daemon_status_tells_another_build(default_box, old_binary):
    assert "outdated" not in default_box.json("daemon", "status")
    default_box.ok("run", "cat", binary=old_binary)
    assert default_box.json("daemon", "status")["outdated"] is True
    assert "latch daemon stop" in default_box.ok("daemon", "status")
    old_binary.unlink()  # The usual case: the update deleted it.
    assert default_box.json("daemon", "status")["outdated"] is True
    default_box.ok("daemon", "stop")
    default_box.start("cat")
    assert default_box.json("daemon", "status")["outdated"] is False
    assert "another build" not in default_box.ok("daemon", "status")
    direct = {"LATCH_RS_SOCKET": str(default_box.sock)}
    assert "outdated" not in default_box.json("daemon", "status", env=direct)


# Language


def test_change_the_language(default_box):
    screen = ready(default_box)
    screen.choose("Idioma")
    screen.choose("Español")
    screen.see("¿Qué querés hacer?", "● LISTO")
    screen.press("Escape")
    screen.see("exit=0")
    default_box.tmux("kill-session", "-t", "screen")
    Screen(default_box).see("¿Qué querés hacer?")
    assert default_box.ok("language").strip() == "es"
    assert "No active sessions" in default_box.ok("sessions")
    assert "Usage:" in default_box.ok("--help")
    default_box.tmux("kill-session", "-t", "screen")
    Screen(default_box, env={"LATCH_LANG": "en"}).see("What do you want to do?")


def test_unknown_language(default_box):
    default_box.ok("language", "es")
    text = assert_clean_failure(default_box.run("language", "xx"))
    assert "en, es" in text
    assert default_box.json("language")["language"] == "es"


# Keys and terminal


@pytest.mark.parametrize("key", ["Escape", "C-c", "C-z"])
def test_leaving_restores_the_terminal(default_box, key):
    screen = ready(default_box)
    screen.press(key)
    screen.see("before", "exit=0")
    assert "What do you want" not in screen.text()
    screen.write("echoed")
    screen.see("echoed")


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_signal_restores_the_terminal(default_box, number):
    screen = ready(default_box)
    os.kill(screen.pid(), number)
    screen.see("before", f"exit={128 + number}")
    screen.write("echoed")
    screen.see("echoed")


def test_going_back_keeps_the_cursor(default_box):
    screen = ready(default_box)
    screen.choose("Background service")
    screen.see("It is not running now")
    screen.press("Escape")
    screen.see("Exit")
    assert screen.cursor().startswith("Background service")


@pytest.mark.parametrize("size", [(80, 24), (50, 24), (30, 24), (200, 50)])
def test_no_state_is_lost_at_any_width(default_box, project, size):
    screen = ready(default_box, size=size, cwd=project)
    words = " ".join(screen.text().split())
    for text in ("● READY", "No sessions running.", "Skill: Claude Code."):
        assert text in words, screen.text()
    screen.choose("Skill")
    screen.see("Back")
    joined = "".join(screen.text().split())
    for text in ("~/demo", "✓installed", "○notinstalled"):
        assert text in joined, screen.text()


def test_resizing_draws_again(default_box):
    screen = ready(default_box)
    for size in ((45, 20), (120, 30), (80, 24)):
        screen.resize(*size)
        screen.see("● READY", "Exit")
        assert screen.text().count("What do you want to do?") == 1
        assert screen.text().count("Exit") == 1


def test_a_long_list_scrolls(default_box):
    names = [f"sleep 30{number:02}" for number in range(25)]
    for name in names:
        default_box.ok("run", name)
    screen = ready(default_box, size=(80, 16))
    screen.choose("Sessions")
    screen.see("Choose a session")
    seen = set()
    for _ in range(26):
        current = screen.cursor()
        assert current, screen.text()
        seen.add(current.split("  ")[0])
        screen.press("Down")
        eventually(lambda: screen.cursor() != current, 2, screen.text())
    assert seen == {*names, "Back"}


def test_escapes_of_a_program_are_shown_as_text(default_box):
    command = "sh -c 'sleep 300' \x1b]0;title\x07 \x1b[2J"
    default_box.start(command)
    screen = ready(default_box)
    screen.choose("Sessions")
    screen.see(r"\u{1b}[2J", "Choose a session")
    screen.press("Enter")
    screen.see(r"\u{1b}]0;title\u{7}", "Close the session")


def test_no_color(default_box):
    colored = ready(default_box).text("-e")
    assert re.search(r"\x1b\[[\d;]*38;", colored)
    default_box.tmux("kill-session", "-t", "screen")
    plain = ready(default_box, env={"NO_COLOR": "1"}).text("-e")
    assert not re.search(r"\x1b\[[\d;]*(3[0-8]|4[0-8]|9\d)[;m]", plain)


def test_without_utf8(default_box):
    default_box.ok("language", "es")
    default_box.ok("skill", "install", "claude", "--user")
    with default_box.terminal(env={"LC_ALL": "C"}) as terminal:
        terminal.see("* LISTO")
        terminal.see("Que queres hacer?")
        assert terminal.seen.isascii()
