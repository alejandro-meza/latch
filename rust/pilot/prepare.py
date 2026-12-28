"""Create a project-local adapter and a copy of the shared Latch skill."""

import argparse
from hashlib import sha256
from pathlib import Path
from shlex import quote

from harnesses import HARNESS_NAMES
from sandbox import ROOT, RUST

SKILL = ROOT / "skills/latch-agent/SKILL.md"
NATIVE = {
    "claude": ".claude",
    "cline": ".cline",
    "kimi": ".kimi",
    "opencode": ".opencode",
    "lumo": ".lumo",
}


def skill_path(name):
    return Path(NATIVE.get(name, ".agents")) / "skills/latch-agent/SKILL.md"


def prepare(name: str, project: Path) -> Path:
    if name not in HARNESS_NAMES:
        raise ValueError("Unknown harness")
    project = project.resolve(strict=True)
    if not project.is_dir() or not RUST.is_file():
        raise ValueError("Select an existing project and build the Rust binary first")
    # Stable within this checkout. Separate projects should not share a daemon.
    agent = name + "-" + sha256(bytes(project)).hexdigest()[:12]
    wrapper = Path(".latch-agents") / name
    script = f"""#!/bin/sh
exec {quote(str(RUST))} --json --agent {agent} "$@"
"""
    hint = f"Use the {name} adapter `./{wrapper}` from this project root. Read `{skill_path(name)}` for commands. Start with `./{wrapper} doctor`.\n"
    files = {
        wrapper: script.encode(),
        wrapper.with_suffix(".md"): hint.encode(),
        skill_path(name): SKILL.read_bytes(),
    }
    # Preflight the whole set. Never follow project links or replace user files.
    for relative, content in files.items():
        path = project / relative
        if any((project / p).is_symlink() for p in (relative, *relative.parents)):
            raise ValueError(f"Refusing project symlink at {relative}")
        if path.exists() and (not path.is_file() or path.read_bytes() != content):
            raise ValueError(f"Existing file differs at {relative}")
        if relative == wrapper and path.exists() and not path.stat().st_mode & 0o100:
            raise ValueError(f"Adapter is not executable at {relative}")
    for relative, content in files.items():
        path = project / relative
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(content)
            if relative == wrapper:
                path.chmod(0o700)
    return project / wrapper


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("harness", choices=HARNESS_NAMES)
    parser.add_argument("project", type=Path)
    options = parser.parse_args()
    try:
        print(prepare(options.harness, options.project))
    except (ValueError, OSError) as error:
        parser.error(str(error))
