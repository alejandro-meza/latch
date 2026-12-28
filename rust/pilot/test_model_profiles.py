"""Prepare each model command with synthetic settings and no provider calls."""

import json
from pathlib import Path
import sys

import pytest

from harnesses import HARNESS_NAMES
from model_trial import TASK, Trial, adapter, main


def test_malformed_provider_reports_setup_error(tmp_path, monkeypatch, capsys):
    config = tmp_path / ".config/kilo/kilo.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"model":"openrouter/example/model","provider":null}')
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("shutil.which", lambda host: "/usr/bin/false")
    monkeypatch.setattr(sys, "argv", ["model_trial.py", "kilo", "--live"])
    assert main() == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["result"] == "setup_error"
    assert not output.err


@pytest.mark.parametrize("host", HARNESS_NAMES)
def test_disposable_host_command(host, tmp_path, monkeypatch):
    if host == "codex" and sys.version_info < (3, 11):
        pytest.skip("Codex pilot requires tomllib")
    user = tmp_path / "user"
    root = tmp_path / "trial"
    user.mkdir()
    root.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-placeholder")
    for key in ("AWS_BEARER_TOKEN_BEDROCK", "LUMO_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    if host in ("kilo", "opencode"):
        config = user / ".config" / host / f"{host}.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"model": "openrouter/example/model"}))
    if host == "claude":
        (user / ".claude").mkdir()
        (user / ".claude/settings.json").write_text(
            '{"model":"test","hooks":{"ignored":true}}'
        )

    def snapshot():
        return {
            p.relative_to(user): p.read_bytes() for p in user.rglob("*") if p.is_file()
        }

    before = snapshot()
    trial = Trial(host, root, Path("/usr/bin/false"))
    configure, _ = adapter(host, acp=host == "cline")
    command = trial.sandbox(configure(trial))
    assert TASK in command
    assert "--unshare-all" in command
    assert not {
        "--model",
        "--yolo",
        "--dangerously-bypass-approvals-and-sandbox",
    } & set(command)
    assert "synthetic-placeholder" not in " ".join(map(str, command))
    assert snapshot() == before
    receipts = list(root.rglob(".*.latch-native.json"))
    assert len(receipts) == 1
    assert receipts[0].is_relative_to(trial.work) or receipts[0].is_relative_to(
        trial.home
    )
    assert "synthetic-placeholder" not in receipts[0].read_text()
    assert all(mode == "--ro-bind" for mode in trial.mounts[::3])
    if host == "codex":
        profile = (trial.home / ".codex/config.toml").read_text()
        assert profile.count('approval_mode = "approve"') == 7
        assert command[command.index("--sandbox") + 1] == "read-only"
    if host == "claude":
        settings = json.loads(command[command.index("--settings") + 1])
        assert settings == {"model": "test", "disableAllHooks": True}
