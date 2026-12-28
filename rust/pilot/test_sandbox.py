import re
import pytest
from sandbox import Sandbox


def pair(box):
    ids = []
    for flags in ([], ["--tmux"]):
        run = box.run("run", *flags, "cat")
        run.check_returncode()
        ids.append(re.search(r"Session ID: ([a-f0-9]{8})", run.stdout)[1])
    return ids


def test_cleanup_after_failure():
    with Sandbox() as control:
        keep = pair(control)
        with pytest.raises(RuntimeError, match="deliberate"):
            with Sandbox() as trial:
                other = pair(trial)
                assert all(sid not in trial.run("sessions").stdout for sid in keep)
                raise RuntimeError("deliberate")
        assert not trial.home.exists() and trial.daemon.poll() is not None
        assert control.daemon.poll() is None
        listing = control.run("sessions").stdout
        assert all(sid not in listing for sid in other)
        for sid in keep:
            assert sid in listing
            control.run("send", sid, "still_here", "--enter").check_returncode()
            control.run(
                "expect", sid, "still_here", "--timeout", "3"
            ).check_returncode()
