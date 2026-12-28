"""Session behavior with the tmux backend."""

import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

from harness import assert_clean_failure, eventually, path_without_tmux
from test_cli_spec import READ_BYTES
from test_pty_session_spec import SHOW_DIRECTORY

MENU = """\
import questionary
answer = questionary.select("Pick:", choices=["alpha", "beta", "gamma"]).ask()
print(f"PICKED:{answer}", flush=True)
"""


def test_simple_command_output(box):
    session = box.start("bash -c 'sleep 1; echo HELLO_TMUX; sleep 5'", "--tmux")
    reply = box.json("expect", session, "HELLO_TMUX", "--timeout", "5")
    assert reply["found"] is True and "HELLO_TMUX" in reply["output"]


def test_missing_tmux_is_rejected(box):
    box.env["PATH"] = path_without_tmux(box)
    text = assert_clean_failure(box.run("run", "--tmux", "cat"))
    assert "tmux" in text
    assert not box.sessions()


def test_questionary_menu(box):
    probe = subprocess.run([sys.executable, "-c", "import questionary"])
    assert probe.returncode == 0, "install questionary next to pytest"
    path = box.script("menu.py", MENU)
    session = box.start(
        f"{sys.executable} {path}", "--tmux", "--expect", "Pick:", "--timeout", "10"
    )
    box.ok("send", session, r"\x1b[B\x1b[B\r")
    box.ok("expect", session, "PICKED:gamma", "--timeout", "5")


def test_control_keys_reach_the_program(box):
    path = box.script("read_bytes.py", READ_BYTES)
    command = f"{sys.executable} {path} 8"
    session = box.start(command, "--tmux", "--expect", "READY")
    box.ok("send", session, r"\r\x1b[A\x1b[B\x03")
    box.ok("expect", session, "GOT 0d1b5b411b5b4203", "--timeout", "5")


def test_text_mixed_with_control_keys(box):
    path = box.script("read_bytes.py", READ_BYTES)
    command = f"{sys.executable} {path} 12"
    session = box.start(command, "--tmux", "--expect", "READY")
    box.ok("send", session, r"hello\rworld\x03")
    expected = (b"hello\rworld\x03").hex()
    box.ok("expect", session, f"GOT {expected}", "--timeout", "5")


def test_appended_output_is_incremental(box):
    session = box.start(box.gate("echo first_part", "echo second_part"), "--tmux")
    box.open_gate(0)
    box.read_until(session, "first_part")
    box.open_gate(1)
    assert "first_part" not in box.read_until(session, "second_part")


def test_blank_screen_is_followed_by_the_whole_menu(box):
    menu = r"printf '? Pick one\n > alpha\n'"
    session = box.start(box.gate(menu), "--tmux")
    box.settle(session)
    box.open_gate()
    seen = box.read_until(session, "alpha")
    assert "? Pick one\n > alpha\n" in seen


def test_unchanged_screen_is_empty(box):
    session = box.start("sh -c 'echo STEADY; sleep 30'", "--tmux", "--expect", "STEADY")
    box.settle(session)
    time.sleep(0.3)
    assert box.read(session) == ""


def test_redrawn_screen_is_returned_whole(box):
    # The new screen appears in one write, so no read can fall in between.
    redraw = r"printf '\033[2J\033[Hnew replaced text\n'"
    session = box.start(box.gate("echo old text", redraw), "--tmux")
    box.open_gate(0)
    box.read_until(session, "old text")
    box.open_gate(1)
    seen = box.read_until(session, "text")
    assert "new replaced text" in seen and "old text" not in seen


def test_finished_program_keeps_its_output(box):
    session = box.start("sh -c 'sleep 1; echo X_FINAL'", "--tmux")
    eventually(lambda: not box.sessions()[session]["alive"])
    assert "X_FINAL" in box.read_until(session, "X_FINAL")
    assert box.sessions()[session]["alive"] is False


def test_program_starts_in_the_requested_directory(box):
    target = box.home / "target"
    target.mkdir()
    path = box.script("directory.py", SHOW_DIRECTORY)
    command = f"{sys.executable} {path}"
    output = box.ok("run", "--tmux", command, "--cwd", target, "--expect", "SHOWN")
    lines = output.split()
    assert f"CWD={target}" in lines and f"PWD={target}" in lines


def test_missing_directory_is_rejected(box):
    result = box.run("run", "--tmux", "touch launched", "--cwd", "/does/not/exist")
    assert_clean_failure(result)
    assert not box.sessions()
    assert not (box.home / "launched").exists()


def test_rebuilt_session_is_operable(box):
    session = box.start("cat", "--tmux")
    box.kill_daemon()
    item = box.sessions()[session]
    assert item["command"] == "cat" and item["backend"] == "tmux"
    box.ok("send", session, "hello", "--enter")
    box.ok("expect", session, "hello", "--timeout", "5")


def test_only_latch_sessions_are_rebuilt(box):
    session = box.start("cat", "--tmux")
    box.tmux("new-session", "-d", "-s", "other", "sleep 300", dedicated=True)
    names = box.tmux("list-sessions", "-F", "#{session_name}", dedicated=True)
    # The server holds the maintenance session besides these two.
    assert {f"latch-{session}", "other"} < set(names.splitlines())
    box.kill_daemon()
    assert set(box.sessions()) == {session}


def test_explicit_environment_with_a_contaminated_server(box):
    box.ok("run", "--tmux", "cat")
    box.tmux("set-environment", "-g", "SECRET", "x", dedicated=True)
    contaminated = box.tmux("show-environment", "-g", "SECRET", dedicated=True)
    assert contaminated == "SECRET=x"
    session = box.rpc(
        "new",
        command="sh -c 'echo FOO=$FOO S=[$SECRET] T=$TERM; sleep 5'",
        backend="tmux",
        env={"PATH": box.env["PATH"], "FOO": "b"},
        cwd=str(box.home),
    )["session_id"]
    box.json("expect", session, r"FOO=b S=\[\] T=\w", "--timeout", "5")


def test_environment_values_stay_out_of_command_lines(box):
    secret = f"private-{os.urandom(8).hex()}"
    leaks = []
    done = threading.Event()

    def watch():
        while not done.is_set():
            for path in Path("/proc").glob("[0-9]*/cmdline"):
                try:
                    if secret.encode() in path.read_bytes():
                        leaks.append(path)
                except OSError:
                    pass

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        box.ok("run", "--tmux", "cat", env={"PRIVATE": secret})
        reply = box.json(
            "run",
            "--tmux",
            "sh -c 'echo LENGTH=${#PRIVATE}; sleep 1'",
            "--expect",
            r"LENGTH=\d+",
            env={"PRIVATE": secret},
        )
    finally:
        done.set()
        watcher.join()
    assert re.search(rf"LENGTH={len(secret)}\b", reply["output"])
    assert not leaks


def test_server_does_not_store_credentials(box):
    credentials = {"CLAUDE_CODE_MESSAGING_TOKEN": "x", "SSH_AUTH_SOCK": "/x/agent"}
    session = box.start("cat", "--tmux", env=credentials)
    for scope in (["-g"], ["-t", f"latch-{session}"]):
        stored = box.tmux("show-environment", *scope, dedicated=True).splitlines()
        # tmux lists a variable that it removes from a session as "-NAME".
        names = {line.split("=", 1)[0] for line in stored if "=" in line}
        assert not names & set(credentials), (scope, stored)


def test_pane_opened_outside_latch_does_not_inherit_credentials(box):
    session = box.start("cat", "--tmux", env={"CLAUDE_CODE_MESSAGING_TOKEN": "x"})
    pane = box.tmux(
        "split-window",
        "-d",
        "-P",
        "-F",
        "#{pane_id}",
        "-t",
        f"latch-{session}",
        "echo T=[$CLAUDE_CODE_MESSAGING_TOKEN]; sleep 30",
        dedicated=True,
    )
    screen = eventually(
        lambda: box.tmux("capture-pane", "-p", "-t", pane, dedicated=True)
    )
    assert "T=[]" in screen


def test_program_that_starts_the_server_keeps_the_callers_environment(box):
    command = "sh -c 'echo FOO=$FOO; sleep 1'"
    output = box.ok(
        "run", "--tmux", command, "--expect", r"FOO=\w", env={"FOO": "b"}
    )
    assert "FOO=b" in output


def test_match_after_redraws_returns_the_last_screen(box):
    frame = r"printf '\033[2J\033[H{}\n'"
    path = box.script(
        "frames.sh",
        "\n".join(
            [
                r"printf '\033[?1049h'",
                frame.format("FRAME 1"),
                "sleep 1",
                frame.format("FRAME 2"),
                "sleep 1",
                frame.format(r"FRAME 3\nREADY"),
                "sleep 300",
            ]
        ),
    )
    reply = box.json("run", "--tmux", f"sh {path}", "--expect", "READY")
    assert reply["found"] is True
    assert "FRAME 3\nREADY" in reply["output"]
    assert "FRAME 1" not in reply["output"] and "FRAME 2" not in reply["output"]


def test_timeout_on_an_animation_returns_one_screen(box):
    path = box.script(
        "animation.sh",
        r"""printf '\033[?1049h'
n=0
while :; do
    n=$((n + 1))
    printf '\033[2J\033[HFRAME %d\n' $n
    sleep 0.1
done
""",
    )
    session = box.start(f"sh {path}", "--tmux")
    reply = box.json("expect", session, "NEVER", "--timeout", "2", code=2)
    assert reply["output"].count("FRAME") == 1


def test_text_added_during_a_wait_is_returned_whole(box):
    command = "sh -c 'echo one; sleep 0.5; echo two; sleep 0.5; echo READY; sleep 300'"
    reply = box.json("run", "--tmux", command, "--expect", "READY")
    assert reply["output"].split() == ["one", "two", "READY"]


def test_cleared_screen_is_not_read_again(box):
    # One write, so no read can fall between the old screen and the new one.
    clear = r"printf 'OLD_SCREEN\n\033[2J\033[HNEW_SCREEN\n'"
    session = box.start(box.gate(clear), "--tmux")
    box.open_gate()
    assert "OLD_SCREEN" not in box.read_until(session, "NEW_SCREEN")


def test_output_longer_than_the_screen_is_kept(box):
    session = box.start(box.gate("seq -f 'line-%g.' 200"), "--tmux")
    box.open_gate()
    reply = box.json("expect", session, r"line-200\.", "--timeout", "5")
    assert "line-1." in reply["output"] and "line-200." in reply["output"]


def test_line_wider_than_the_pane_is_not_split(box):
    session = box.start(box.gate(r"printf '%0250d\nend\n' 0"), "--tmux")
    box.open_gate()
    output = box.read_until(session, "end")
    assert "0" * 250 + "\nend\n" in output
    assert all(line == line.rstrip() for line in output.splitlines())


REPORT_SIZE = """\
import os, signal, time
def report(*_):
    size = os.get_terminal_size()
    with open("sizes", "a") as log:
        log.write(f"{size.columns}x{size.lines}\\n")
signal.signal(signal.SIGWINCH, report)
report()
print("READY", flush=True)
while True:
    time.sleep(0.05)
"""


def test_attached_terminal_does_not_resize_the_session(box):
    path = box.script("report_size.py", REPORT_SIZE)
    session = box.start(f"{sys.executable} {path}", "--tmux", "--expect", "READY")

    def size():
        place = ["-t", f"latch-{session}", "#{window_width}x#{window_height}"]
        return box.tmux("display-message", "-p", *place, dedicated=True)

    for terminal in ((80, 24), (240, 70)):
        with box.terminal("attach", session, size=terminal) as person:
            person.see("READY")
            assert size() == "200x50"
            assert person.leave() == 0
        assert size() == "200x50"
    assert set((box.home / "sizes").read_text().split()) == {"200x50"}


def test_larger_terminal_is_blank_around_the_session(box):
    session = box.start(box.gate("exit"), "--tmux")
    with box.terminal("attach", session, size=(240, 70)) as person:
        person.see("Ctrl-] leaves it running")
        drawn = person.read(wait=0.5)
        # tmux draws its dots as text or with the line-drawing character set.
        assert "\N{MIDDLE DOT}" not in drawn and "~~" not in drawn
        assert person.leave() == 0


def test_agent_works_while_a_person_is_attached(box):
    session = box.start("cat", "--tmux")
    with box.terminal("attach", session) as person:
        person.see(session)
        box.ok("send", session, "from-agent", "--enter")
        assert box.json("expect", session, "from-agent", "--timeout", "5")["found"]
        person.see("from-agent")
        screen = box.json("output", session, "--screen")["output"]
        # Neither the status line nor the smaller terminal shows up.
        assert set(screen.split()) == {"from-agent"}
        person.type(b"from-person\r")
        assert box.json("expect", session, "from-person", "--timeout", "5")["found"]


def test_attaching_leaves_no_credentials(box):
    session = box.start("cat", "--tmux")
    env = {"SSH_AUTH_SOCK": "/x/agent", "CLAUDE_CODE_MESSAGING_TOKEN": "x"}
    with box.terminal("attach", session, env=env) as person:
        person.see(session)
        for scope in (["-g"], ["-t", f"latch-{session}"]):
            stored = box.tmux("show-environment", *scope, dedicated=True)
            assert "/x/agent" not in stored and "MESSAGING" not in stored


def test_program_that_ends_while_attached(box):
    session = box.start(box.gate("echo FINAL; exit"), "--tmux")
    with box.terminal("attach", session) as person:
        person.see(session)
        assert "ended" not in person.read()
        box.open_gate()
        person.see("FINAL")
        person.see("program ended")
        assert person.leave() == 0
    assert "FINAL" in box.ok("output", session, "--screen")


def test_kill_releases_the_attached_terminal(box):
    other = box.start("cat", "--tmux")
    session = box.start("cat", "--tmux")
    with box.terminal("attach", session) as person:
        person.see(session)
        box.ok("kill", session)
        assert person.wait() == 0
        assert other not in person.read()
