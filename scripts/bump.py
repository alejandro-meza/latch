#!/usr/bin/env python3
"""Bump the version of latch: a commit `vX.Y.Z` and an annotated tag on it.

The version is declared in `rust/Cargo.toml` and recorded in `rust/Cargo.lock`.
Both must agree, or every build with `--locked` fails. Only this script should
change them.

    python3 scripts/bump.py --check                       # checks the version
    python3 scripts/bump.py minor -m "effect; effect"     # bump, commit and tag
    python3 scripts/bump.py 0.3.0 -m "..." --dry-run      # shows the plan, writes nothing

It does not push: publishing is a separate step.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "latch-rs"
MANIFEST = ROOT / "rust" / "Cargo.toml"
LOCK = ROOT / "rust" / "Cargo.lock"

# The version of [package] or, in the lock file, of the entry of this package.
_MANIFEST_RE = re.compile(
    r'(^\[package\]\n(?:(?!\[).*\n)*?version = ")(\d+)\.(\d+)\.(\d+)(?="$)', re.MULTILINE
)
_LOCK_RE = re.compile(
    rf'(^name = "{PACKAGE}"\nversion = ")(\d+)\.(\d+)\.(\d+)(?="$)', re.MULTILINE
)


class BumpError(Exception):
    pass


# ── Version ───────────────────────────────────────────────────────────────────

def read_version(text: str, pattern: re.Pattern[str] = _MANIFEST_RE) -> tuple[int, int, int]:
    matches = pattern.findall(text)
    if len(matches) != 1:
        raise BumpError(f"expected one version of {PACKAGE}, found {len(matches)}")
    return tuple(int(x) for x in matches[0][1:])  # type: ignore[return-value]


def next_version(current: tuple[int, int, int], spec: str) -> tuple[int, int, int]:
    major, minor, patch = current
    if spec == "major":
        return (major + 1, 0, 0)
    if spec == "minor":
        return (major, minor + 1, 0)
    if spec == "patch":
        return (major, minor, patch + 1)
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", spec)
    if not m:
        raise BumpError(f"invalid version: {spec!r} (use major, minor, patch or X.Y.Z)")
    new = tuple(int(x) for x in m.groups())
    if new <= current:
        raise BumpError(f"{fmt(new)} is not greater than the current {fmt(current)}")
    return new  # type: ignore[return-value]


def fmt(v: tuple[int, int, int]) -> str:
    return ".".join(str(x) for x in v)


def version_problems(manifest_text: str, lock_text: str) -> list[str]:
    """What breaks the single version of the package. Empty when it is sound."""
    versions = []
    problems = []
    for path, text, pattern in (
        (MANIFEST, manifest_text, _MANIFEST_RE),
        (LOCK, lock_text, _LOCK_RE),
    ):
        try:
            versions.append(read_version(text, pattern))
        except BumpError as e:
            problems.append(f"{path.relative_to(ROOT)}: {e}")
    if len(set(versions)) > 1:
        problems.append(
            f"Cargo.toml declares {fmt(versions[0])} and Cargo.lock {fmt(versions[1])}"
        )
    return problems


def locked_version() -> str:
    """The version that Cargo reports when it may not touch the lock file."""
    r = subprocess.run(
        ["cargo", "metadata", "--manifest-path", str(MANIFEST), "--format-version", "1",
         "--locked", "--offline", "--filter-platform", "x86_64-unknown-linux-gnu"],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise BumpError(f"cargo rejects the new version: {r.stderr.strip()}")
    packages = json.loads(r.stdout)["packages"]
    return next(p["version"] for p in packages if p["name"] == PACKAGE)


# ── Git ───────────────────────────────────────────────────────────────────────

def git(*args: str) -> str:
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise BumpError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout.strip()


def check_git_preconditions(tag: str) -> None:
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch != "main":
        raise BumpError(f"bump on main (current branch: {branch})")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise BumpError("commit the pending changes first: the bump commit carries only the version")
    if git("tag", "--list", tag):
        raise BumpError(f"the tag {tag} already exists")


# ── Commands ──────────────────────────────────────────────────────────────────

def cmd_check() -> int:
    problems = version_problems(MANIFEST.read_text(), LOCK.read_text())
    if problems:
        for p in problems:
            print(f"✗ {p}")
        return 1
    print(f"✓ version {fmt(read_version(MANIFEST.read_text()))} in Cargo.toml and Cargo.lock")
    return 0


def cmd_bump(spec: str, message: str | None, dry_run: bool) -> int:
    before = {path: path.read_text() for path in (MANIFEST, LOCK)}
    problems = version_problems(before[MANIFEST], before[LOCK])
    if problems:
        raise BumpError("the version is inconsistent: " + "; ".join(problems))

    current = read_version(before[MANIFEST])
    new = next_version(current, spec)
    tag = f"v{fmt(new)}"
    check_git_preconditions(tag)
    if not dry_run and not message:
        raise BumpError('the tag message is missing: -m "<effects, separated by ;>"')

    tag_message = f"{tag} — {message}" if message else f"{tag} — <message>"
    print(f"  {fmt(current)} → {fmt(new)}")
    print(f"  commit: {tag}")
    print(f"  tag:    {tag_message}")
    if dry_run:
        print("  (dry-run: nothing was written)")
        return 0

    try:
        for path, pattern in ((MANIFEST, _MANIFEST_RE), (LOCK, _LOCK_RE)):
            path.write_text(pattern.sub(rf"\g<1>{fmt(new)}", before[path]))
        seen = locked_version()
        if seen != fmt(new):
            raise BumpError(f"cargo still reports {seen}")
    except (BumpError, OSError):
        for path, text in before.items():
            path.write_text(text)
        raise

    git("commit", "-q", "-m", tag, "--", *(str(path.relative_to(ROOT)) for path in before))
    git("tag", "-a", tag, "-m", tag_message)

    if git("cat-file", "-t", tag) != "tag":
        raise BumpError(f"{tag} is not an annotated tag")
    if git("rev-parse", f"{tag}^{{commit}}") != git("rev-parse", "HEAD"):
        raise BumpError(f"{tag} does not point at the bump commit")

    print(f"  ✓ {git('log', '--oneline', '-1')}  ← {tag} (annotated)")
    print("\nNext steps (not done by this script):")
    print("  ./install.sh         # build and install the new version")
    print("  latch daemon stop    # per namespace: a running daemon keeps the old code")
    print("  git push origin main && git push origin " + tag + "   # never --tags")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Bump the version of latch (commit and annotated tag).")
    ap.add_argument("spec", nargs="?", help="major | minor | patch | X.Y.Z")
    ap.add_argument("-m", "--message", help="effects of the release, for the tag message")
    ap.add_argument("--dry-run", action="store_true", help="show the plan without writing")
    ap.add_argument("--check", action="store_true", help="only check that the version is consistent")
    args = ap.parse_args(argv)
    try:
        if args.check:
            return cmd_check()
        if not args.spec:
            ap.error("expected major, minor, patch, X.Y.Z or --check")
        return cmd_bump(args.spec, args.message, args.dry_run)
    except (BumpError, OSError) as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
