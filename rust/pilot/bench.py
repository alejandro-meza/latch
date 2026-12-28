"""Measure complete CLI calls on one disposable daemon.

To compare two builds, run it once for each with LATCH_PILOT_BINARY.
"""

import argparse
import json
import math
import platform
import re
import statistics
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sandbox import Sandbox, RUST


def measure(clients, rounds, metric, version):
    samples = {name: [] for name in clients}
    failures = {name: [] for name in clients}
    for i in range(rounds + 1):  # first round warms each client
        for name, (box, binary, sid) in clients.items():
            marker = f"LATCH_BENCH_{uuid.uuid4().hex}"
            start = time.perf_counter_ns()
            try:
                if metric in ("version", "sessions"):
                    result = box.run(metric, client=binary)
                else:
                    box.run(
                        "send", sid, marker, "--enter", client=binary
                    ).check_returncode()
                    result = box.run(
                        "expect", sid, marker, "--timeout", "5", client=binary
                    )
                elapsed = (time.perf_counter_ns() - start) / 1e6
                result.check_returncode()
                if metric == "version":
                    ok = result.stdout == version
                elif metric == "sessions":
                    ok = f"{sid}  cat  alive  (pty)" in result.stdout
                else:
                    # Never match the pattern printed in the CLI's own preamble.
                    body = result.stdout.partition("Pattern found\n")[2]
                    ok = body.splitlines().count(marker) == 1
                if not ok:
                    raise ValueError(f"unexpected response: {result.stdout!r}")
                if i:
                    samples[name].append(round(elapsed, 3))
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                failures[name].append({"round": i, "error": str(exc)})
    for name, ms in samples.items():
        stats = {
            "median_ms": round(statistics.median(ms), 3) if ms else None,
            "p95_ms": sorted(ms)[math.ceil(0.95 * len(ms)) - 1] if ms else None,
            "failures": failures[name],
        }
        print(metric, name, stats, flush=True)
        yield name, dict(stats, samples_ms=ms)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=30)
    parser.add_argument("--stage", choices=("basic", "full"), default="full")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    clients = {"rust": RUST}
    results = {}
    with Sandbox() as box:
        versions = {k: box.run("version", client=v).stdout for k, v in clients.items()}
        report = dict(
            created_at=datetime.now(timezone.utc).isoformat(),
            rounds=args.rounds,
            python=platform.python_version(),
            tmux=box.run("-V", client="tmux").stdout.strip(),
            versions=versions,
            benchmarks=results,
        )
        for backend, command, flags in [
            ("pty", "cat", []),
            ("tmux", "stty -echo; cat", ["--tmux"]),
        ]:
            started = box.run("run", *flags, command)
            started.check_returncode()
            sid = re.search(r"Session ID: ([a-f0-9]{8})\b", started.stdout)[1]
            metrics = ["version", "sessions"] if backend == "pty" else []
            if args.stage == "full":
                metrics.append(backend)
            for metric in metrics:
                results[metric] = dict(
                    measure(
                        {k: (box, v, sid) for k, v in clients.items()},
                        args.rounds,
                        metric,
                        versions["rust"],
                    )
                )
            box.run("kill", sid).check_returncode()
            if args.stage == "basic":
                break
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    return int(
        any(row["failures"] for metric in results.values() for row in metric.values())
    )


if __name__ == "__main__":
    raise SystemExit(main())
