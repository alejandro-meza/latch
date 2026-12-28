"""Upgrade and roll back two extracted releases while sessions stay open."""

import argparse
import json
from pathlib import Path
import re

from sandbox import Sandbox

FOREIGN = "#!/bin/sh\necho another program\n"


def verify(first: Path, second: Path):
    with Sandbox() as box:
        prefix = box.home / ".local"
        ctl = prefix / "bin/latch-rs-ctl"
        foreign = prefix / "bin/latch"
        foreign.parent.mkdir(parents=True)
        foreign.write_text(FOREIGN)
        foreign.chmod(0o755)

        def run(client, *args):
            result = box.run(*args, client=client)
            result.check_returncode()
            return result.stdout

        def outer(*args):
            return box.run(*args)

        def managed(*args):
            return json.loads(run(ctl, "exec", "cross", "--", "latch", "--json", *args))

        # The manager's exec mode must clear the sandbox socket, while calls
        # outside the child continue to use the daemon that it points to.
        outer_id = re.search(r"Session ID: (\w+)", outer("run", "cat").stdout)[1]
        run(first / "install.sh")
        try:
            current = prefix / "lib/latch-rs/current"
            original = current.readlink()
            managed_id = managed("run", "--tmux", "cat")["session_id"]
            runtime = Path(managed("doctor")["socket"]).parent
            pid = (runtime / "latch.pid").read_text()
            for state in ("first", "second", "rollback"):
                if state == "second":
                    run(second / "install.sh")
                elif state == "rollback":
                    run(ctl, "rollback")
                assert (current.readlink() == original) == (state != "second")
                assert (runtime / "latch.pid").read_text() == pid
                assert box.daemon.poll() is None
                assert foreign.read_text() == FOREIGN
                outer_text = f"outer-{state}"
                managed_text = f"managed-{state}"
                outer("send", outer_id, outer_text, "--enter").check_returncode()
                managed("send", managed_id, managed_text, "--enter")
                captured = outer("expect", outer_id, outer_text, "--timeout", "3")
                captured.check_returncode()
                body = captured.stdout.partition("Pattern found")[2]
                assert outer_text in body.splitlines()
                reply = managed("expect", managed_id, managed_text, "--timeout", "3")
                assert managed_text in reply["output"].splitlines()
            managed("kill", managed_id)
        finally:
            managed("stop")
        run(ctl, "uninstall")
        assert foreign.read_text() == FOREIGN
        assert box.daemon.poll() is None
        assert outer_id in outer("sessions").stdout
        outer("kill", outer_id).check_returncode()
    print("Verified upgrade and rollback with live PTY and tmux sessions")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    args = parser.parse_args()
    verify(args.first.resolve(strict=True), args.second.resolve(strict=True))
