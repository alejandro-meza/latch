"""Session behavior with the PTY backend."""

import sys
import time

from harness import assert_clean_failure, eventually

SHOW_DIRECTORY = """\
import os, time
print("CWD=" + os.getcwd(), flush=True)
print("PWD=" + os.environ["PWD"], flush=True)
print("SHOWN", flush=True)
time.sleep(30)
"""


def test_new_session_is_alive_and_registered(box):
    session = box.start("cat")
    item = box.sessions()[session]
    assert item["alive"] is True and item["backend"] == "pty"


def test_program_sees_a_terminal(box):
    path = box.script("tty.sh", "test -t 0 && test -t 1 && echo IS_A_TTY\nsleep 5\n")
    assert "Pattern found" in box.ok("run", f"sh {path}", "--expect", "IS_A_TTY")


def test_removed_session_is_unknown(box):
    session = box.start("cat")
    box.ok("kill", session)
    assert session not in box.sessions()
    assert box.json("output", session, code=1)["code"] == "not_found"


def test_read_without_pending_output(box):
    session = box.start("cat")
    started = time.monotonic()
    assert box.read(session) == ""
    assert time.monotonic() - started < 2


def test_echo_of_a_sent_line(box):
    session = box.start("cat")
    box.ok("send", session, "hello", "--enter")
    assert "hello" in box.read_until(session, "hello")


def test_pattern_appears(box):
    session = box.start("sh -c 'sleep 1; echo HIT; sleep 30'")
    reply = box.json("expect", session, "HIT", "--timeout", "10")
    assert reply["found"] is True and "HIT" in reply["output"]


def test_timeout_keeps_the_session_and_partial_output(box):
    session = box.start(box.gate("echo HELLO"))
    box.settle(session)
    box.open_gate()
    reply = box.json("expect", session, "NEVER_APPEARS", "--timeout", "1", code=2)
    assert reply["found"] is False and "HELLO" in reply["output"]
    assert box.sessions()[session]["alive"]


def test_match_ignores_ansi_codes(box):
    colored = r"printf '\033[31mSTRIP\033[32mTEST\033[0m\n'"
    session = box.start(box.gate(colored, colored))
    box.settle(session)
    box.open_gate(0)
    reply = box.json("expect", session, "STRIPTEST", "--strip-ansi", "--timeout", "5")
    assert reply["found"] is True
    # Control: the escape inside the word hides it from a plain wait.
    box.settle(session)
    box.open_gate(1)
    box.json("expect", session, "STRIPTEST", "--timeout", "1", code=2)


def test_kill_stops_the_process(box):
    path = box.script("pid.sh", "echo $$ > pid\nexec sleep 300\n")
    session = box.start(f"sh {path}")
    pid_file = box.home / "pid"
    pid = int(eventually(lambda: pid_file.exists() and pid_file.read_text().strip()))
    assert pid in box.processes()
    box.ok("kill", session)
    eventually(lambda: pid not in box.processes(), message="the program survived")


def test_colored_text_is_cleaned(box):
    session = box.start(box.gate(r"printf '\033[32mgreen\033[0m'"))
    box.settle(session)
    box.open_gate()
    assert box.read_until(session, "green", "--strip-ansi") == "green"


def test_program_starts_in_the_requested_directory(box):
    target = box.home / "target"
    target.mkdir()
    path = box.script("directory.py", SHOW_DIRECTORY)
    output = box.ok(
        "run", f"{sys.executable} {path}", "--cwd", target, "--expect", "SHOWN"
    )
    lines = output.split()
    assert f"CWD={target}" in lines and f"PWD={target}" in lines


def test_missing_directory_is_rejected(box):
    result = box.run("run", "touch launched", "--cwd", "/does/not/exist")
    assert_clean_failure(result)
    assert not box.sessions()
    assert not (box.home / "launched").exists()


def test_explicit_environment(box):
    box.ok("run", "cat", env={"SECRET": "x"})
    session = box.rpc(
        "new",
        command="sh -c 'echo FOO=$FOO S=[$SECRET]; sleep 5'",
        env={"PATH": box.env["PATH"], "FOO": "b"},
        cwd=str(box.home),
    )["session_id"]
    assert "FOO=b S=[]" in box.read_until(session, "S=[")
