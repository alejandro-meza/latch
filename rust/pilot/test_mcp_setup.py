"""Exercise the shipped configurator without opening any user profiles."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

import pytest

from harnesses import HARNESS_NAMES
from sandbox import RUST


@pytest.fixture
def profile(tmp_path):
    home = tmp_path / "private"
    home.mkdir(mode=0o700)
    policy = home / 'policy "quoted" ñ.json'
    policy.write_text(
        json.dumps({"programs": {"echo": {"argv": ["/usr/bin/cat"], "cwd": str(home)}}})
    )
    target = home / "host settings"
    env = dict(
        HOME=str(home), TMPDIR=str(home), TMUX_TMPDIR=str(home), PATH="/usr/bin:/bin"
    )

    def invoke(host, *args, ok=True, file=target, config=policy):
        command = [RUST, "--json", "mcp-setup", host, "--file", file]
        if "--remove" not in args:
            command.extend(["--config", config])
        proc = subprocess.run(
            [*command, *args],
            cwd=home,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert "synthetic-setting" not in proc.stdout + proc.stderr
        assert proc.returncode == (0 if ok else 1), proc
        result = json.loads(proc.stdout)
        assert result["v"] == 1 and result["ok"] is ok
        return result

    return target, policy, invoke


def existing(host):
    if host == "codex":
        return '# synthetic-setting\n[mcp_servers.before]\ncommand = "keep"\n'
    if host == "goose":
        return "# synthetic-setting\nextensions: # keep\n  before:\n    cmd: keep\n"
    section = {"before": {"command": "keep"}}
    key = "mcpServers"
    if host in ("kilo", "opencode"):
        key = "mcp"
        if host == "opencode":
            section = {"servers": section}
    return (
        json.dumps({"provider": "synthetic-setting", key: section}, indent=3) + "\r\n"
    )


def entry_for(host, source):
    if host == "codex":
        # Parse the two JSON-compatible assignments also on Python 3.10.
        section = source.split("[mcp_servers.latch_native]\n")[1]
        return {
            k: json.loads(v)
            for k, v in (line.split(" = ", 1) for line in section.splitlines())
        }
    if host == "goose":
        return json.loads(source.split("  latch_native: ")[1].splitlines()[0])
    doc = json.loads(source)
    if host == "opencode":
        return doc["mcp"]["servers"]["latch_native"]
    if host == "kilo":
        return doc["mcp"]["latch_native"]
    return doc["mcpServers"]["latch_native"]


@pytest.mark.parametrize("host", HARNESS_NAMES)
@pytest.mark.parametrize("prior", [True, False], ids=["existing", "new"])
def test_preview_apply_repeat_and_revert(profile, host, prior):
    target, policy, invoke = profile
    original = existing(host).encode()
    if prior:
        target.write_bytes(original)
        target.chmod(0o640)
    before = set(target.parent.iterdir())
    preview = invoke(host)
    assert preview["status"] == "preview"
    assert set(target.parent.iterdir()) == before
    if prior:
        assert target.read_bytes() == original
    applied = invoke(host, "--apply")
    assert applied["status"] == "applied"
    assert applied["registration"] == preview["registration"]
    receipt = Path(applied["receipt"])
    assert "synthetic-setting" not in receipt.read_text()
    assert receipt.stat().st_mode & 0o777 == 0o600
    assert target.stat().st_mode & 0o777 == (0o640 if prior else 0o600)
    written = target.read_bytes()
    source = written.decode()
    if prior:
        assert "synthetic-setting" in source and "before" in source
    if host == "kilo" and not prior:
        assert json.loads(source)["$schema"] == "https://app.kilo.ai/config.json"
        assert "permission" not in json.loads(source)
    entry = entry_for(host, source)
    assert entry == applied["registration"]["latch_native"]
    if host == "cline":
        entry = entry["transport"]
        assert entry["type"] == "stdio"
    command = entry.get("cmd", entry.get("command"))
    argv = command if isinstance(command, list) else [command, *entry["args"]]
    assert argv == [str(RUST), "mcp", "--config", str(policy)]
    assert invoke(host, "--apply")["status"] == "unchanged"
    assert target.read_bytes() == written
    policy.unlink()
    assert invoke(host, "--remove")["status"] == "removed"
    assert not receipt.exists()
    if prior:
        assert target.read_bytes() == original
    else:
        assert not target.exists()


@pytest.mark.parametrize("host", HARNESS_NAMES)
def test_unmanaged_collision_and_external_changes(profile, host):
    target, _, invoke = profile
    target.write_text(existing(host))
    receipt = Path(invoke(host, "--apply")["receipt"])
    installed = target.read_bytes()
    target.write_bytes(installed + b" ")
    for action in ("--remove", "--apply"):
        invoke(host, action, ok=False)
        assert target.read_bytes() == installed + b" " and receipt.exists()
    target.write_bytes(installed)
    receipt.unlink()
    invoke(host, "--apply", ok=False)
    invoke(host, "--remove", ok=False)
    assert target.read_bytes() == installed and not receipt.exists()


@pytest.mark.parametrize(
    "host,body",
    [
        ("kilo", '{"mcp":false}'),
        ("opencode", '{"mcp":{"servers":null}}'),
        ("kimi", '{"mcpServers":{},"mcpServers":{}}'),
        ("claude", "[]"),
        ("cline", "{incomplete"),
        ("goose", "extensions: disabled"),
        ("codex", "[broken"),
    ],
)
def test_reject_ambiguous_settings(profile, host, body):
    target, _, invoke = profile
    target.write_text(body)
    before = set(target.parent.iterdir())
    invoke(host, "--apply", ok=False)
    assert set(target.parent.iterdir()) == before and target.read_text() == body


def test_refuse_unsafe_paths_and_invalid_policy(profile):
    target, policy, invoke = profile
    invoke("pi", "--apply", file="relative", ok=False)
    invoke("pi", "--apply", config=policy.name, ok=False)
    invoke("pi", "--apply", "--binary", "relative", ok=False)
    invoke("pi", "--apply", file=policy, ok=False)
    other = target.with_name("other")
    other.write_text("{}")
    target.symlink_to(other)
    invoke("pi", "--apply", ok=False)
    target.unlink()
    target.hardlink_to(other)
    invoke("pi", "--apply", ok=False)
    target.unlink()
    link = target.with_name("link")
    link.symlink_to(target.parent, target_is_directory=True)
    invoke("pi", "--apply", file=link / target.name, ok=False)
    assert other.read_text() == "{}"
    policy.write_text('{"programs":{}}')
    invoke("pi", "--apply", ok=False)
    assert not target.exists()


def test_setup_serializes_writers_and_recovers_interruption(profile):
    target, _, invoke = profile
    target.write_bytes(b"{}")
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda _: invoke("pi", "--apply"), range(12)))
    assert [r["status"] for r in replies].count("applied") == 1
    assert [r["status"] for r in replies].count("unchanged") == 11
    receipt = Path(replies[0]["receipt"])
    # An interruption between receipt and profile publication leaves original bytes.
    target.write_bytes(b"{}")
    assert invoke("pi", "--apply")["status"] == "applied"
    invoke("lumo", "--remove", ok=False)
    invoke("pi", "--apply", "--binary", "/usr/bin/true", ok=False)
    assert invoke("pi", "--remove")["status"] == "removed"
    assert target.read_bytes() == b"{}" and not receipt.exists()


def test_receipt_link_and_altered_receipt_cannot_drive_removal(profile):
    target, policy, invoke = profile
    receipt = Path(invoke("pi")["receipt"])
    receipt.symlink_to(policy)
    invoke("pi", "--apply", ok=False)
    receipt.unlink()
    invoke("pi", "--apply")
    installed = target.read_bytes()
    state = json.loads(receipt.read_text())
    state["offset"] = len(installed) + 100
    receipt.write_text(json.dumps(state))
    invoke("pi", "--remove", ok=False)
    assert target.read_bytes() == installed
