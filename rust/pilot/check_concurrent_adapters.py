"""Run all ten generated adapters together in a private project on Linux."""

from concurrent.futures import ThreadPoolExecutor
import json

from harnesses import HARNESS_NAMES
from prepare import prepare
from sandbox import Sandbox


def check():
    with Sandbox(start=False) as box, ThreadPoolExecutor(max_workers=20) as pool:
        del box.env["LATCH_RS_SOCKET"]
        project = box.home / "shared"
        project.mkdir()
        adapters = {name: prepare(name, project) for name in HARNESS_NAMES}

        def call(name, *args):
            result = box.run(*args, client=adapters[name], cwd=project)
            result.check_returncode()
            reply = json.loads(result.stdout)
            assert reply["v"] == 1 and reply["ok"], reply
            return reply

        def launch(job):
            name, backend = job
            flags = ["--tmux"] if backend == "tmux" else []
            return call(name, "run", *flags, "cat")["session_id"]

        def exchange(job):
            name, backend = job
            sid = sessions[job]
            marker = f"round-{cycle}-{name}-{backend}"
            call(name, "send", sid, marker, "--enter")
            reply = call(name, "expect", sid, marker, "--timeout", "5")
            lines = reply["output"].splitlines()
            assert marker in lines and set(lines) <= {"", marker}, reply

        def verify(name):
            rows = call(name, "sessions")["sessions"]
            assert len(rows) == 2 and all(row["alive"] for row in rows), rows
            assert {r["backend"]: r["id"] for r in rows} == {
                backend: sessions[name, backend] for backend in ("pty", "tmux")
            }, rows

        jobs = [(name, kind) for name in adapters for kind in ("pty", "tmux")]
        try:
            for cycle in range(3):
                sessions = dict(zip(jobs, pool.map(launch, jobs), strict=True))
                list(pool.map(verify, adapters))
                list(pool.map(exchange, jobs))
                list(pool.map(lambda name: call(name, "stop"), HARNESS_NAMES[::2]))
                list(pool.map(verify, HARNESS_NAMES[1::2]))
                list(pool.map(lambda name: call(name, "stop"), HARNESS_NAMES[1::2]))
                print(f"Round {cycle + 1}: 10 agents, 20 sessions, isolated shutdown")
        finally:
            # Wait for any already submitted jobs even if a sibling failed.
            pool.shutdown(wait=True)
            for name in adapters:
                call(name, "stop")


if __name__ == "__main__":
    check()
