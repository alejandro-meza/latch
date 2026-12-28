"""Concurrent readers must respect deadlines without stealing pending output."""

from concurrent.futures import ThreadPoolExecutor
import time

import pytest

from sandbox import Sandbox
from test_agents import invoke


@pytest.mark.parametrize("backend", [(), ("--tmux",)])
def test_reader_deadline_includes_queue_time(backend):
    with Sandbox() as box, ThreadPoolExecutor(max_workers=1) as pool:
        sid = invoke(box, "--json", "run", *backend, "cat")["session_id"]
        first = pool.submit(
            invoke, box, "--json", "expect", sid, "RELEASE", "--timeout", "5"
        )
        try:
            # Give the first client time to take the cursor. It must keep
            # reading while a second client checks for other pending output.
            time.sleep(0.2)
            assert not first.done()
            started = time.monotonic()
            pending = invoke(box, "--json", "output", sid)
            assert pending["output"] == ""
            assert time.monotonic() - started < 1.5
            started = time.monotonic()
            missed = invoke(
                box, "--json", "expect", sid, "MISSING", "--timeout", "1", status=2
            )
            elapsed = time.monotonic() - started
            assert 0.9 <= elapsed < 2.5
            assert missed["code"] == "timeout" and missed["output"] == ""
            assert not first.done()
        finally:
            invoke(box, "--json", "send", sid, "RELEASE", "--enter")
        assert "RELEASE" in first.result(timeout=2)["output"]
        assert invoke(box, "--json", "output", sid)["output"] == ""
