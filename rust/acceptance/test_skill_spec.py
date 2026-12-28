"""Install, check, and remove the bundled skill."""

import hashlib
import json

import pytest

from harness import ROOT, assert_clean_failure

SKILL = (ROOT / "skills/latch/SKILL.md").read_bytes()
FOLDERS = {"claude": ".claude", "agents": ".agents"}


def copy_in(root, destination="claude"):
    return root / FOLDERS[destination] / "skills/latch/SKILL.md"


def snapshot(root):
    """Everything below root, with content and modification time."""
    return {
        path: (path.lstat().st_mtime_ns, path.is_file() and path.read_bytes())
        for path in root.rglob("*")
    }


@pytest.fixture
def project(default_box):
    """A git repository inside the private home, and a folder within it."""
    root = default_box.home / "demo"
    (root / ".git").mkdir(parents=True)
    (root / "src/deep").mkdir(parents=True)
    return root


def make_outdated(copy):
    """Rewrite an installed copy as an older release would have left it."""
    copy.write_bytes(b"older skill\n")
    seal = {"version": "0.0.1", "sha256": hashlib.sha256(copy.read_bytes()).hexdigest()}
    (copy.parent / ".latch-seal.json").write_text(json.dumps(seal))


def states(box, **options):
    report = box.json("skill", "status", **options)
    return {
        (item["scope"], item["destination"]): item["state"]
        for item in report["copies"]
    }


def test_install_for_the_user(default_box):
    default_box.ok("skill", "install", "claude", "agents", "--user")
    for destination in FOLDERS:
        assert copy_in(default_box.home, destination).read_bytes() == SKILL
    assert not (default_box.home / ".latch-rs").exists()
    assert not default_box.processes()


def test_install_in_the_current_repository(default_box, project):
    default_box.ok("skill", "install", "claude", "--project", cwd=project / "src/deep")
    assert copy_in(project).read_bytes() == SKILL
    assert not (project / "src/deep/.claude").exists()
    assert not (default_box.home / ".claude").exists()


def test_install_without_a_repository_uses_the_directory(default_box):
    plain = default_box.home / "plain"
    plain.mkdir()
    default_box.ok("skill", "install", "claude", "--project", cwd=plain)
    assert copy_in(plain).exists()


def test_install_in_a_given_project(default_box, project):
    default_box.ok("skill", "install", "agents", "--project", project)
    assert copy_in(project, "agents").read_bytes() == SKILL
    missing = default_box.home / "missing"
    result = default_box.run("skill", "install", "agents", "--project", missing)
    assert_clean_failure(result)
    assert not missing.exists()


@pytest.mark.parametrize(
    "arguments", [["claude"], ["--user"], ["claude", "--user", "--project"]]
)
def test_scope_and_destination_are_required(default_box, arguments):
    before = snapshot(default_box.home)
    result = default_box.run("skill", "install", *arguments)
    assert_clean_failure(result, code=2)
    assert default_box.json("skill", "install", *arguments, code=1)["code"] == "usage"
    assert snapshot(default_box.home) == before


def test_installing_twice_changes_nothing(default_box):
    default_box.ok("skill", "install", "claude", "--user")
    before = snapshot(default_box.home)
    assert "already installed" in default_box.ok("skill", "install", "claude", "--user")
    assert snapshot(default_box.home) == before


def test_a_copy_from_another_version_is_updated(default_box):
    default_box.ok("skill", "install", "claude", "--user")
    copy = copy_in(default_box.home)
    make_outdated(copy)
    assert states(default_box)["user", "claude"] == "outdated"
    default_box.ok("skill", "install", "claude", "--user")
    assert copy.read_bytes() == SKILL
    assert states(default_box)["user", "claude"] == "current"


@pytest.mark.parametrize("action", ["install", "remove"])
def test_an_edited_copy_is_kept(default_box, action):
    default_box.ok("skill", "install", "claude", "--user")
    copy = copy_in(default_box.home)
    copy.write_text("mine\n")
    text = assert_clean_failure(default_box.run("skill", action, "claude", "--user"))
    assert str(copy) in text and "--force" in text
    assert copy.read_text() == "mine\n"
    failure = default_box.json("skill", action, "claude", "--user", code=1)
    assert failure["code"] == "skill_conflict"


def test_force_replaces_an_edited_copy(default_box):
    copy = copy_in(default_box.home)
    copy.parent.mkdir(parents=True)
    copy.write_text("mine\n")
    default_box.ok("skill", "install", "claude", "--user", "--force")
    assert copy.read_bytes() == SKILL


@pytest.mark.parametrize("link", ["skills", "skills/latch", "skills/latch/SKILL.md"])
@pytest.mark.parametrize("action", ["install", "remove"])
def test_links_are_never_followed(default_box, link, action):
    real = default_box.home / "elsewhere"
    (real / "latch").mkdir(parents=True)
    (real / "latch/SKILL.md").write_text("shared\n")
    path = default_box.home / ".claude" / link
    path.parent.mkdir(parents=True)
    path.symlink_to(real / link.removeprefix("skills").lstrip("/"))
    before = snapshot(default_box.home)
    for force in ([], ["--force"]):
        result = default_box.run("skill", action, "claude", "--user", *force)
        assert str(path) in assert_clean_failure(result)
    assert snapshot(default_box.home) == before
    assert states(default_box)["user", "claude"] == "linked"


@pytest.mark.parametrize("destination", FOLDERS)
@pytest.mark.parametrize("action", ["install", "remove"])
def test_project_skill_rejects_linked_destination(
    default_box, project, destination, action
):
    elsewhere = default_box.home / "elsewhere"
    copy = copy_in(elsewhere, destination)
    copy.parent.mkdir(parents=True)
    copy.write_text("shared\n")
    folder = FOLDERS[destination]
    link = project / folder
    link.symlink_to(elsewhere / folder, target_is_directory=True)

    report = default_box.json("skill", "status", "--project", project)
    assert any(
        item["path"] == str(copy_in(project, destination)) and item["state"] == "linked"
        for item in report["copies"]
    )
    before = snapshot(elsewhere)
    result = default_box.run(
        "skill", action, destination, "--project", project, "--force"
    )
    assert f"{link} is a symbolic link" in assert_clean_failure(result)
    assert snapshot(elsewhere) == before


def test_linked_user_claude_folder_is_allowed(default_box):
    elsewhere = default_box.home / "elsewhere"
    elsewhere.mkdir()
    (default_box.home / ".claude").symlink_to(elsewhere, target_is_directory=True)
    default_box.ok("skill", "install", "claude", "--user")
    assert (elsewhere / "skills/latch/SKILL.md").read_bytes() == SKILL
    default_box.ok("skill", "remove", "claude", "--user")
    assert not (elsewhere / "skills/latch/SKILL.md").exists()


def test_skill_escapes_control_characters_in_paths(default_box):
    project = default_box.home / "project\x1b\t\x7f\u009b\nend"
    project.mkdir()
    copy = copy_in(project)
    escaped = str(default_box.home / r"project\u{1b}\t\u{7f}\u{9b}\nend")
    status = default_box.ok("skill", "status", "--project", project)
    assert escaped + "/.claude/skills/latch/SKILL.md" in status
    assert str(project) not in status
    report = default_box.json("skill", "status", "--project", project)
    assert str(copy) in [item["path"] for item in report["copies"]]

    copy.parent.mkdir(parents=True)
    copy.write_text("mine\n")
    args = ("skill", "install", "claude", "--project", project)
    text = assert_clean_failure(default_box.run(*args))
    assert escaped + "/.claude/skills/latch/SKILL.md" in text
    assert str(project) not in text
    assert str(copy) in default_box.json(*args, code=1)["message"]


def test_one_conflict_stops_every_destination(default_box):
    copy = copy_in(default_box.home)
    copy.parent.mkdir(parents=True)
    copy.write_text("mine\n")
    result = default_box.run("skill", "install", "agents", "claude", "--user")
    assert_clean_failure(result)
    assert not (default_box.home / ".agents").exists()


def test_status_shows_every_state(default_box, project):
    default_box.ok("skill", "install", "claude", "agents", "--user")
    make_outdated(copy_in(default_box.home, "agents"))
    edited = copy_in(project)
    edited.parent.mkdir(parents=True)
    edited.write_text("mine\n")
    before = snapshot(default_box.home)
    assert states(default_box, cwd=project) == {
        ("user", "claude"): "current",
        ("user", "agents"): "outdated",
        ("project", "claude"): "modified",
        ("project", "agents"): "missing",
    }
    text = default_box.ok("skill", "status", cwd=project)
    for root in (default_box.home, project):
        for destination in FOLDERS:
            assert str(copy_in(root, destination)) in text
    assert snapshot(default_box.home) == before
    other = default_box.json("skill", "status", "--project", project)
    assert other["project"] == str(project)


def test_an_identical_copy_without_a_seal_is_current(default_box):
    copy = copy_in(default_box.home)
    copy.parent.mkdir(parents=True)
    copy.write_bytes(SKILL)
    assert states(default_box)["user", "claude"] == "current"
    # Installing adopts it, so that the next release can update it.
    default_box.ok("skill", "install", "claude", "--user")
    assert (copy.parent / ".latch-seal.json").exists()


def test_the_home_is_not_a_project(default_box):
    report = default_box.json("skill", "status")
    assert report["project"] is None
    assert {item["scope"] for item in report["copies"]} == {"user"}
    for directory in ([], [default_box.home]):
        result = default_box.run("skill", "install", "claude", "--project", *directory)
        assert "--user" in assert_clean_failure(result)
    assert not (default_box.home / ".claude").exists()


def test_remove_keeps_the_other_skills(default_box):
    default_box.ok("skill", "install", "claude", "--user")
    other = default_box.home / ".claude/skills/other/SKILL.md"
    other.parent.mkdir()
    other.write_text("other\n")
    default_box.ok("skill", "remove", "claude", "--user")
    assert not copy_in(default_box.home).parent.exists()
    assert other.read_text() == "other\n"


def test_remove_keeps_files_of_the_person(default_box):
    default_box.ok("skill", "install", "claude", "--user")
    folder = copy_in(default_box.home).parent
    (folder / "notes.md").write_text("mine\n")
    default_box.ok("skill", "remove", "claude", "--user")
    assert [path.name for path in folder.iterdir()] == ["notes.md"]


def test_remove_without_a_copy(default_box):
    assert "was not installed" in default_box.ok("skill", "remove", "claude", "--user")
    assert not (default_box.home / ".claude").exists()


def test_skill_takes_no_namespace(default_box):
    result = default_box.run("--agent", "claude", "skill", "status")
    assert "--agent" in assert_clean_failure(result)
