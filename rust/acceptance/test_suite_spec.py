"""Checks for acceptance suite isolation, coverage, and documentation."""

import ast
import os
from pathlib import Path
import re
import subprocess
import sys

from harness import ROOT, Sandbox, running

HERE = Path(__file__).parent
CORE_SECTIONS = ("cli", "daemon", "pty-session", "tmux-session")


def test_documentation_does_not_assume_the_python_version():
    """That version was never published: the documentation cannot rely on it."""
    readme = (ROOT / "README.md").read_text()
    assert "a Python program that was never published" in " ".join(readme.split())
    spanish = (ROOT / "README_es.md").read_text()
    assert "un programa en Python que nunca se publicó" in " ".join(spanish.split())
    current = [*ROOT.glob("README*.md"), *(ROOT / "guide").glob("*.md")]
    reports = [*(ROOT / "rust").glob("*.md"), *(ROOT / "rust/packaging").glob("*.md")]
    assert len(current) > 1 and len(reports) > 1
    needs_it = re.compile(r"v0\.5\.0|pip3? (?:un)?install latch|~/\.latch/|from latch import")
    for path in current + reports:
        assert not needs_it.search(path.read_text()), path


def test_no_python_latch_is_reachable(box):
    """Neither the suite nor the programs it starts can fall back to Python."""
    code = "import importlib.util as u; print(u.find_spec('latch'))"
    probe = subprocess.run(
        [sys.executable, "-c", code],
        cwd=box.home,
        env=box.env,
        capture_output=True,
        text=True,
    )
    assert probe.stdout.strip() == "None", (
        "run the suite from an environment without latch"
    )
    loading = re.compile(r"^\s*(?:from|import)\s+latch\b", re.MULTILINE)
    assert not [path for path in HERE.glob("*.py") if loading.search(path.read_text())]


def test_active_sessions_of_the_user_are_untouched(monkeypatch):
    with Sandbox() as user:
        user.tmux("-f", "/dev/null", "new-session", "-d", "-s", "desk", "sleep 300")
        kept = [user.start("cat"), user.start("cat", "--tmux")]
        # The suite is launched from inside that user's tmux and agent.
        inherited = {
            "HOME": str(user.home),
            "TMUX": f"{user.home}/tmux-{os.getuid()}/default,1,0",
            "TMUX_PANE": "%0",
            "TMUX_TMPDIR": str(user.home),
            "LATCH_AGENT": user.agent,
            "LATCH_RS_SOCKET": str(user.sock),
        }
        for name, value in inherited.items():
            monkeypatch.setenv(name, value)
        before = sorted(user.processes())
        with Sandbox() as trial:
            assert not {"TMUX", "TMUX_PANE", "LATCH_RS_SOCKET"} & set(trial.env)
            assert trial.env["HOME"] == trial.env["TMUX_TMPDIR"] == str(trial.home)
            trial.tmux("-f", "/dev/null", "new-session", "-d", "sleep 300")
            own = {trial.start("cat"), trial.start("cat", "--tmux")}
            assert set(trial.sessions()) == own
            daemon = trial.daemon_pid()
            assert daemon in trial.processes()
        assert not trial.home.exists() and not trial.processes()
        assert not running(daemon)
        assert sorted(user.processes()) == before
        assert set(user.sessions()) == set(kept)
        assert user.tmux("list-sessions", "-F", "#{session_name}") == "desk"


def test_acceptance_scenarios_are_traced():
    """Check row validity, uniqueness, and test coverage in the four core tables."""
    readme = (HERE / "README.md").read_text()
    for section in CORE_SECTIONS:
        module = HERE / f"test_{section.replace('-', '_')}_spec.py"
        defined = {
            node.name
            for node in ast.parse(module.read_text()).body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
        }
        _, heading, remainder = readme.partition(f"\n### {section}\n")
        assert heading, f"Missing README section for {section}"
        table, _, _ = remainder.partition("\n### ")
        listed = set()
        seen = set()
        for line in table.splitlines():
            if "|" not in line:
                continue
            cells = [
                cell.strip()
                for cell in line.strip().removeprefix("|").removesuffix("|").split("|")
            ]
            assert len(cells) == 3, f"Invalid row in {section}: {line}"
            if cells == ["Scenario", "Tests", "Mapping"] or all(
                re.fullmatch(r":?-{3,}:?", cell) for cell in cells
            ):
                continue

            scenario, tests, mapping = cells
            assert scenario, f"Missing scenario name in {section}: {line}"
            if tests == "Not applicable":
                assert mapping, f"Missing reason for {section} / {scenario}"
                names = frozenset()
            else:
                assert re.fullmatch(r"`test_\w+`(?:\s*,\s*`test_\w+`)*", tests), (
                    f"Invalid test list for {section} / {scenario}: {tests}"
                )
                names = frozenset(re.findall(r"`(test_\w+)`", tests))
                unknown = names - defined
                assert not unknown, (
                    f"Unknown tests in {module.name} for {scenario}: "
                    f"{', '.join(sorted(unknown))}"
                )
                listed.update(names)

            key = (scenario, names)
            assert key not in seen, f"Repeated scenario and tests in {section}: {scenario}"
            seen.add(key)

        missing = defined - listed
        assert not missing, (
            f"{module.name} tests missing from the README: {', '.join(sorted(missing))}"
        )
