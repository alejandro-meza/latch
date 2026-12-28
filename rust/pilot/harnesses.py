"""Safely report installed agent CLI versions and top-level help."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


HARNESS_NAMES = (
    "claude",
    "codex",
    "kimi",
    "kilo",
    "opencode",
    "cline",
    "goose",
    "pi",
    "lumo",
    "agy",
)
TIMEOUT_SECONDS = 20
MAX_OUTPUT = 12_000


def probe(names: tuple[str, ...] = HARNESS_NAMES) -> list[dict[str, object]]:
    """Run only --version and --help with isolated home, cwd, tmp and XDG dirs."""
    path = os.environ.get("PATH", os.defpath)
    env_base = {
        "PATH": path,
        "TERM": "dumb",
        "CI": "1",
    }
    results = []
    with tempfile.TemporaryDirectory(prefix="latch-harness-probe-") as temporary:
        root = Path(temporary)
        for name in names:
            exe = shutil.which(name, path=path)
            if exe is None:
                results.append({"harness": name, "installed": False})
                continue
            isolated = root / name
            dirs = {
                key: isolated / value
                for key, value in {
                    "HOME": "home",
                    "TMPDIR": "tmp",
                    "XDG_CONFIG_HOME": "xdg/config",
                    "XDG_DATA_HOME": "xdg/data",
                    "XDG_CACHE_HOME": "xdg/cache",
                    "XDG_STATE_HOME": "xdg/state",
                }.items()
            }
            for directory in dirs.values():
                directory.mkdir(parents=True, exist_ok=True)
            cwd = isolated / "cwd"
            cwd.mkdir()
            env = {**env_base, **{key: str(value) for key, value in dirs.items()}}
            item: dict[str, object] = {
                "harness": name,
                "installed": True,
                "executable": exe,
            }
            for flag in ("--version", "--help"):
                try:
                    completed = subprocess.run(
                        [exe, flag],
                        cwd=cwd,
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        timeout=TIMEOUT_SECONDS,
                        check=False,
                    )
                    item[flag.lstrip("-")] = {
                        "exit_code": completed.returncode,
                        "output": completed.stdout[:MAX_OUTPUT],
                        "truncated": len(completed.stdout) > MAX_OUTPUT,
                    }
                except subprocess.TimeoutExpired:
                    item[flag.lstrip("-")] = {
                        "error": f"timed out after {TIMEOUT_SECONDS}s"
                    }
                except OSError as error:
                    item[flag.lstrip("-")] = {"error": str(error)}
            results.append(item)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON"
    )
    args = parser.parse_args()
    results = probe()
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for result in results:
            print(
                f"## {result['harness']}: {'installed' if result['installed'] else 'not found'}"
            )
            if result["installed"]:
                for key in ("version", "help"):
                    record = result.get(key, {})
                    print(f"### --{key} (exit {record.get('exit_code', '?')})")
                    print(
                        record.get("output", record.get("error", "")),
                        end="" if record.get("output", "").endswith("\n") else "\n",
                    )
