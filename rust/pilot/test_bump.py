"""scripts/bump.py: version arithmetic, then real bumps in a disposable repository."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
VERSIONED = ("rust/Cargo.toml", "rust/Cargo.lock")

_spec = importlib.util.spec_from_file_location("bump", ROOT / "scripts/bump.py")
bump = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bump)


def sources():
    return [(ROOT / name).read_text() for name in VERSIONED]


def test_version_is_consistent():
    assert bump.version_problems(*sources()) == []


def test_check_detects_a_stale_lock():
    manifest, lock = sources()
    version = bump.fmt(bump.read_version(manifest))
    stale = manifest.replace(f'version = "{version}"', 'version = "9.9.9"', 1)
    assert stale != manifest
    assert len(bump.version_problems(stale, lock)) == 1


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("patch", (0, 1, 1)),
        ("minor", (0, 2, 0)),
        ("major", (1, 0, 0)),
        ("0.4.0", (0, 4, 0)),
    ],
)
def test_next_version(spec, expected):
    assert bump.next_version((0, 1, 0), spec) == expected


@pytest.mark.parametrize("spec", ["0.1.0", "0.0.9", "1.2", "v0.2.0", "bigger"])
def test_next_version_rejects_invalid_or_not_greater(spec):
    with pytest.raises(bump.BumpError):
        bump.next_version((0, 1, 0), spec)


def test_read_version_ignores_dependencies_and_needs_a_declaration():
    package = '[package]\nname = "latch-rs"\nversion = "0.1.0"\n'
    assert bump.read_version(package + '[dependencies.x]\nversion = "9.9.9"\n') == (
        0,
        1,
        0,
    )
    with pytest.raises(bump.BumpError):
        bump.read_version('[package]\nname = "x"\n[dependencies.x]\nversion = "0.1.0"\n')


class Repo:
    """A copy with only what the script and Cargo read, on its own main branch."""

    def __init__(self, root):
        self.root = root
        for name in (*VERSIONED, "scripts/bump.py"):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, root / name)
        shutil.copytree(ROOT / "rust/src", root / "rust/src")
        # No hook, signature or identity of the user takes part.
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
            **{
                f"GIT_{role}_{field}": value
                for role in ("AUTHOR", "COMMITTER")
                for field, value in (("NAME", "test"), ("EMAIL", "test@example.com"))
            },
        }
        self.git("init", "-q", "-b", "main")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "start")

    def run(self, *args):
        return subprocess.run(
            args, cwd=self.root, env=self.env, capture_output=True, text=True
        )

    def git(self, *args):
        result = self.run("git", *args)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    def bump(self, *args):
        return self.run(sys.executable, "scripts/bump.py", *args)

    def state(self):
        files = [(self.root / name).read_text() for name in VERSIONED]
        return files, self.git("rev-parse", "HEAD"), self.git("tag")


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


def test_bump_commits_only_the_version_and_tags_it(repo):
    result = repo.bump("99.0.0", "-m", "one effect")
    assert result.returncode == 0, result.stderr
    changed = repo.git("show", "--format=", "--name-only", "HEAD").splitlines()
    assert sorted(changed) == sorted(VERSIONED)
    assert repo.git("show", "--format=", "--numstat", "HEAD").split()[::3] == ["1", "1"]
    assert repo.git("log", "-1", "--format=%s") == "v99.0.0"
    assert repo.git("cat-file", "-t", "v99.0.0") == "tag"
    assert repo.git("rev-parse", "v99.0.0^{commit}") == repo.git("rev-parse", "HEAD")
    assert "one effect" in repo.git("tag", "-n1", "v99.0.0")
    metadata = repo.run(
        *("cargo", "metadata", "--manifest-path", "rust/Cargo.toml"),
        *("--format-version", "1", "--locked", "--offline"),
        *("--filter-platform", "x86_64-unknown-linux-gnu"),
    )
    assert metadata.returncode == 0, metadata.stderr
    versions = {p["name"]: p["version"] for p in json.loads(metadata.stdout)["packages"]}
    assert versions["latch-rs"] == "99.0.0"


def test_bump_refuses_pending_changes(repo):
    path = repo.root / "rust/src/main.rs"
    path.write_text(path.read_text() + "\n")
    before = repo.state()
    result = repo.bump("99.0.0", "-m", "one effect")
    assert result.returncode == 1 and result.stderr.strip()
    assert repo.state() == before


def test_bump_restores_both_files_when_cargo_fails(repo):
    tools = repo.root / "tools"
    tools.mkdir()
    (tools / "cargo").write_text("#!/bin/sh\nexit 1\n")
    (tools / "cargo").chmod(0o755)
    before = repo.state()
    repo.env["PATH"] = f"{tools}:{repo.env['PATH']}"
    result = repo.bump("99.0.0", "-m", "one effect")
    assert result.returncode == 1 and "cargo" in result.stderr
    assert repo.state() == before
