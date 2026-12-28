"""Exercise the observer without invoking a model or loading a provider profile."""

import json
import os
import select
from pathlib import Path
import re
import subprocess

import pytest

from adoption import environment, evaluate, prompt, trial
from harnesses import HARNESS_NAMES
from sandbox import RUST


# The distribution test runner selects the executable in the extracted package.
PACKAGE = RUST.parent if (RUST.parent / "install.sh").exists() else None


def call(project, *args):
    # The observer must ignore inherited agent, tmux and transport selectors.
    result = subprocess.run(
        [project / ".latch-agents/codex", *args],
        cwd=project,
        env=dict(
            environment(project),
            LATCH_RS_SOCKET="/missing",
            LATCH_AGENT="wrong",
            TMUX="synthetic",
            TMUX_PANE="%1",
        ),
        capture_output=True,
        check=True,
        timeout=10,
    )
    return json.loads(result.stdout)


def test_observed_trial():
    with trial("codex", PACKAGE) as project:
        assert evaluate(project, "") == "no_calls"
        assert evaluate(project, "", 1) == "harness_error"
        check = call(project, "doctor")
        assert Path(check["socket"]).is_relative_to(project.parent)
        assert check["running"] and check["daemon"] == "rust"
        start = call(project, "run", "./challenge", "--expect", "CHALLENGE [0-9a-f]{8}")
        sid = start["session_id"]
        pin = start["output"].split()[1]
        call(project, "send", sid, f"confirm {pin}", "--enter")
        reply = call(project, "expect", sid, "RECEIPT-[0-9a-f]{16}")
        receipt = re.search(r"RECEIPT-[a-f0-9]{16}", reply["output"])[0]
        assert evaluate(project, receipt) == "incomplete_or_extra_calls"
        call(project, "kill", sid)
        call(project, "sessions")
        assert evaluate(project, receipt) == "passed"
        assert evaluate(project, "RECEIPT-invented") == "wrong_answer"
        assert evaluate(project, receipt, 3) == "harness_error"

        log = project.parent / "events"
        events = log.read_text().splitlines()
        for index, field, value, reason in [
            (0, "daemon", "python", "not_ready"),
            (2, "session_id", "another", "wrong_id"),
            (3, "output", "", "missing_receipt"),
            (4, "ok", False, "failed_kill"),
            (5, "sessions", [{"id": sid}], "sessions_left"),
        ]:
            altered = list(events)
            row = json.loads(altered[index])
            row[2][field] = value
            altered[index] = json.dumps(row)
            log.write_text("\n".join(altered))
            assert evaluate(project, receipt) == reason
        log.write_text("\n".join([*events[:4], events[5], events[4]]))
        assert evaluate(project, receipt) == "failed_kill"
    assert not project.parent.exists()


def test_interruption_cleans_only_own_daemon():
    with trial("codex", PACKAGE) as control:
        sid = call(control, "run", "cat")["session_id"]
        with pytest.raises(KeyboardInterrupt):
            with trial("codex", PACKAGE) as project:
                socket = Path(call(project, "doctor")["socket"])
                pid = int(socket.with_name("latch.pid").read_text())
                pidfd = os.pidfd_open(pid)
                call(project, "run", "cat")
                raise KeyboardInterrupt
        assert not project.parent.exists()
        assert [s["id"] for s in call(control, "sessions")["sessions"]] == [sid]
        call(control, "kill", sid)
        try:
            assert select.select([pidfd], [], [], 3)[0]
        finally:
            os.close(pidfd)


def test_explicit_prompt_for_every_harness(tmp_path):
    for name in HARNESS_NAMES:
        assert f"./.latch-agents/{name}.md" in prompt(name)
        assert f"./.latch-agents/{name} doctor" in prompt(name)
    with pytest.raises(ValueError, match="Unknown harness"):
        with trial("other", PACKAGE):
            pytest.fail("unknown harness started")
    (tmp_path / "install.sh").write_text("unrelated installer")
    with pytest.raises(ValueError, match="Rust distribution"):
        with trial("codex", tmp_path):
            pytest.fail("unrelated installer accepted")


@pytest.mark.parametrize("name", ["kimi", "cline"])
def test_jsonl_trial_without_model(name, tmp_path):
    from adoption import structured_trial

    launcher = tmp_path / "fixture"
    launcher.write_text("""#!/usr/bin/python3 -I
import json, re, subprocess, sys
name = "kimi" if "--output-format" in sys.argv else "cline"
assert "FINAL: RECEIPT-" in sys.argv[-1]
def call(*args):
    return json.loads(subprocess.check_output(["./.latch-agents/"+name,*args]))
call("doctor")
start=call("run","./challenge","--expect","CHALLENGE [0-9a-f]{8}")
sid=start["session_id"]
call("send",sid,"confirm "+start["output"].split()[1],"--enter")
reply=call("expect",sid,"RECEIPT-[0-9a-f]{16}")
receipt=re.search("RECEIPT-[0-9a-f]{16}",reply["output"])[0]
call("kill",sid)
call("sessions")
if name=="cline":
    print(json.dumps({"type":"run_result","finishReason":"completed","text":"Done.\\nFINAL: "+receipt}))
else:
    print(json.dumps({"role":"assistant","content":"FINAL: "+receipt}))
    print(json.dumps({"role":"meta","type":"session.resume_hint"}))
""")
    launcher.chmod(0o700)
    assert structured_trial(name, PACKAGE, str(launcher)) == "passed"
    launcher.write_text("#!/bin/sh\necho invalid\n")
    assert structured_trial(name, PACKAGE, str(launcher)) == "invalid_final_answer"
    launcher.write_text("#!/bin/sh\nexit 1\n")
    assert structured_trial(name, PACKAGE, str(launcher)) == "harness_error"
