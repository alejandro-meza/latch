"""Fixtures and prerequisites of the native acceptance suite."""

import os
import shutil
import sys

import pytest

from harness import BINARY, Sandbox


def pytest_sessionstart(session):
    """Fail instead of skipping: a partial run would look like a pass."""
    if not os.access(BINARY, os.X_OK):
        raise pytest.UsageError(
            f"No Latch binary at {BINARY}. Build it or set LATCH_ACCEPTANCE_BINARY."
        )
    if not shutil.which("tmux", path="/usr/bin:/bin"):
        raise pytest.UsageError("The acceptance suite needs tmux in /usr/bin or /bin.")


@pytest.fixture
def box():
    """A private home whose caller selects a named agent."""
    with Sandbox() as sandbox:
        yield sandbox


@pytest.fixture
def default_box():
    """A private home whose caller selects no target at all."""
    with Sandbox(agent=None) as sandbox:
        yield sandbox


@pytest.fixture(params=["pty", "tmux"])
def backend(request):
    """The `run` flags for each backend."""
    return ["--tmux"] if request.param == "tmux" else []


@pytest.fixture(autouse=True)
def without_python_latch():
    """No test may load the Python implementation."""
    yield
    assert not [name for name in sys.modules if name.split(".")[0] == "latch"]
