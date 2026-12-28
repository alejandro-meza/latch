"""Test an extracted Linux release with LATCH_PACKAGE set to its directory.

Set LATCH_PREVIOUS_PACKAGE to an extracted release that predates the latch
launcher to upgrade from that build instead of a simulated one.
"""

import concurrent.futures
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import stat
import subprocess
import tempfile
import unittest

CHECKOUT = Path(__file__).resolve().parents[2]
MANAGED_LATCH = "../lib/latch-rs/current/latch-rs"


class PackageBuildTests(unittest.TestCase):
    def test_build_rejects_cargo_files_of_another_user(self):
        with tempfile.TemporaryDirectory(prefix="latch-build-guard-", dir="/tmp") as tmp:
            parent = Path(tmp) / "shared parent"
            scripts = parent / "checkout/scripts"
            scripts.mkdir(parents=True)
            build = scripts / "package-rust.sh"
            shutil.copy2(CHECKOUT / "scripts/package-rust.sh", build)
            tools = Path(tmp) / "tools"
            tools.mkdir()
            for name, text in (
                ("rustc", "echo 'rustc ran' >&2; exit 1"),
                # Only root can give a file away, so pretend that it has another owner.
                ("stat", 'echo "$FAKE_OWNER"'),
            ):
                (tools / name).write_text(f"#!/bin/sh\n{text}\n")
                (tools / name).chmod(0o755)
            for planted in (".cargo", "rust-toolchain", "rust-toolchain.toml"):
                path = parent / planted
                path.symlink_to("missing")
                for owner, refused in ((os.getuid() + 1, True), (os.getuid(), False)):
                    with self.subTest(planted=planted, refused=refused):
                        env = dict(
                            os.environ,
                            PATH=f"{tools}:/usr/bin:/bin",
                            FAKE_OWNER=str(owner),
                        )
                        result = subprocess.run(
                            [build], env=env, capture_output=True, text=True, timeout=5
                        )
                        self.assertEqual(result.returncode, 1)
                        self.assertEqual("rustc ran" in result.stderr, not refused)
                        self.assertEqual(str(path) in result.stderr, refused)
                path.unlink()


class InstallTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        package = os.environ.get("LATCH_PACKAGE")
        if not package:
            raise unittest.SkipTest(
                "Set LATCH_PACKAGE to an extracted release directory"
            )
        cls.release = Path(package).resolve(strict=True)
        for name in ("install.sh", "SHA256SUMS", "README.md"):
            if not (cls.release / name).is_file():
                raise ValueError(f"Missing {name} in LATCH_PACKAGE ({cls.release})")

    def setUp(self):
        # Keep the private HOME short enough for the native Unix socket paths.
        workspace = tempfile.TemporaryDirectory(prefix="latch-dist-", dir="/tmp")
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name).resolve()
        self.home = root / "home"
        self.cwd = root / "client"
        tmux = root / "tmux"
        tmp = root / "tmp"
        for directory in (self.home, self.cwd, tmux, tmp):
            directory.mkdir(mode=0o700)

        self.default_prefix = self.home / ".local"
        self.prefix = root / "custom prefix"
        self.stable = self.default_prefix / "bin" / "latch"
        self.stable.parent.mkdir(parents=True)
        self.stable_source = '#!/usr/bin/env python3\nprint("stable Python latch")\n'
        self.stable.write_text(self.stable_source, encoding="utf-8")
        self.stable.chmod(0o755)
        self.env = {
            "HOME": str(self.home),
            "TMPDIR": str(tmp),
            "TMUX_TMPDIR": str(tmux),
            "PATH": f"{self.stable.parent}:/usr/bin:/bin",
            "LANG": "C",
            "LC_ALL": "C",
        }
        self.package = root / "package"
        shutil.copytree(self.release, self.package)

    def invoke(self, *args, cwd=None, env=None, success=True, timeout=30):
        result = subprocess.run(
            args,
            cwd=self.cwd if cwd is None else cwd,
            env=self.env if env is None else env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            timeout=timeout,
        )
        self.assertEqual(
            result.returncode == 0,
            success,
            f"{args!r} exited {result.returncode}\n{result.stdout}{result.stderr}",
        )
        return result

    def install(self, *args, package=None, env=None, success=True):
        return self.invoke(
            "./install.sh", *args, cwd=package or self.package, env=env, success=success
        )

    def fail_on_path(self, path, *commands):
        tools = self.cwd / "failing-tools"
        tools.mkdir(exist_ok=True)
        for command in commands:
            wrapper = tools / command
            wrapper.write_text(
                "#!/bin/sh\n"
                "for arg do\n"
                '    if [ "$arg" = "$LATCH_TEST_FAIL_PATH" ]; then\n'
                '        echo "injected failure for $arg" >&2\n'
                "        exit 1\n"
                "    fi\n"
                "done\n"
                f'exec /usr/bin/{command} "$@"\n'
            )
            wrapper.chmod(0o755)
        return dict(
            self.env,
            PATH=f"{tools}:{self.env['PATH']}",
            LATCH_TEST_FAIL_PATH=str(path),
        )

    def checkout_version(self):
        manifest = (CHECKOUT / "rust/Cargo.toml").read_text(encoding="utf-8")
        return re.search(r'^version = "(.+)"$', manifest, re.MULTILINE)[1]

    def json_reply(self, *args, env=None):
        result = self.invoke(*args, env=env)
        reply = json.loads(result.stdout)
        self.assertEqual(reply["v"], 1)
        self.assertIs(reply["ok"], True)
        return reply

    def current_release(self, prefix):
        current = prefix / "lib" / "latch-rs" / "current"
        self.assertTrue(current.is_symlink())
        release = current.resolve(strict=True)
        self.assertTrue(release.is_dir())
        return os.readlink(current)

    def assert_stable_latch(self):
        self.assertEqual(self.stable.read_text(encoding="utf-8"), self.stable_source)
        self.assertEqual(self.invoke("latch").stdout, "stable Python latch\n")

    def assert_no_launchers(self, prefix):
        for name in ("latch-rs", "latch-rs-ctl"):
            self.assertFalse(os.path.lexists(prefix / "bin" / name))
        # The default prefix holds the unmanaged stable command.
        if prefix != self.default_prefix:
            self.assertFalse(os.path.lexists(prefix / "bin/latch"))

    def assert_managed_latch(self, prefix):
        self.assertEqual(os.readlink(prefix / "bin/latch"), MANAGED_LATCH)
        version = (self.package / "VERSION").read_text().strip()
        self.assertEqual(
            self.invoke(prefix / "bin/latch", "version").stdout, f"latch v{version}\n"
        )

    def test_custom_prefix_is_idempotent_and_runs_a_scoped_pty(self):
        self.install("--prefix", self.prefix)
        cli = self.prefix / "bin" / "latch-rs"
        ctl = self.prefix / "bin" / "latch-rs-ctl"
        version = self.json_reply(cli, "--json", "version")["version"]
        self.assertIsInstance(version, str)
        self.assertTrue(version)

        release = self.current_release(self.prefix)
        inventory = set((self.prefix / "lib" / "latch-rs" / "releases").iterdir())
        self.install("--prefix", self.prefix)
        self.assertEqual(self.current_release(self.prefix), release)
        self.assertEqual(
            set((self.prefix / "lib" / "latch-rs" / "releases").iterdir()), inventory
        )
        self.assertIn(str(release), self.invoke(ctl, "status").stdout)
        self.assert_stable_latch()

        # Start with an explicit socket selector to prove exec clears it.
        socket_override = self.cwd / "unused.sock"
        env = dict(self.env, LATCH_RS_SOCKET=str(socket_override))
        scoped = (ctl, "exec", "codex", "--")
        listing = self.invoke(*scoped, "env", env=env).stdout.splitlines()
        child = dict(line.split("=", 1) for line in listing)
        self.assertEqual(child["LATCH_AGENT"], "codex")
        self.assertNotIn("LATCH_RS_SOCKET", child)
        self.assertNotEqual(child["PATH"], self.env["PATH"])
        self.assertIn(str(self.stable.parent), child["PATH"].split(os.pathsep))

        def session(*args):
            return self.json_reply(*scoped, "latch", "--json", *args, env=env)

        socket = self.home / ".latch-rs" / "codex" / ".latch" / "latch.sock"
        try:
            doctor = session("doctor")
            self.assertEqual(doctor["socket"], str(socket))
            self.assertEqual(doctor["daemon"], "rust")
            self.assertIs(doctor["ready"], True)
            self.assertIs(doctor["running"], False)

            command = r"""sh -c 'read line; printf "reply:%s\n" "$line"; exec cat'"""
            started = session("run", command)
            self.assertEqual(started["backend"], "pty")
            sid = started["session_id"]
            self.assertRegex(sid, r"^[0-9a-f]{8}$")
            rows = session("sessions")["sessions"]
            self.assertEqual([row["id"] for row in rows], [sid])
            self.assertIs(rows[0]["alive"], True)
            session("send", sid, "package-smoke", "--enter")
            reply = session("expect", sid, "reply:package-smoke", "--timeout", "3")
            self.assertIs(reply["found"], True)
            self.assertIn("reply:package-smoke", reply["output"])
            self.assertTrue(socket.is_socket())
        finally:
            self.invoke(cli, "--agent", "codex", "stop")

        self.assertFalse(socket.exists())
        self.assert_stable_latch()

    def test_default_prefix_and_uninstall_preserve_other_files(self):
        other_bin = self.stable.parent / "other-tool"
        other_file = self.default_prefix / "share" / "unrelated.txt"
        other_file.parent.mkdir()
        for path in (other_bin, other_file):
            path.write_text("unrelated\n", encoding="utf-8")

        self.install()
        cli = self.default_prefix / "bin" / "latch-rs"
        ctl = self.default_prefix / "bin" / "latch-rs-ctl"
        self.current_release(self.default_prefix)
        self.json_reply(cli, "--json", "version")
        self.assert_stable_latch()

        self.invoke(ctl, "uninstall")
        self.assert_no_launchers(self.default_prefix)
        self.assert_stable_latch()
        for path in (other_bin, other_file):
            self.assertEqual(path.read_text(encoding="utf-8"), "unrelated\n")

    def test_refuses_foreign_binary(self):
        foreign = self.prefix / "bin" / "latch-rs"
        foreign.parent.mkdir(parents=True)
        foreign.write_text(
            "#!/bin/sh\nprintf 'foreign latch-rs\\n'\n", encoding="utf-8"
        )
        foreign.chmod(0o755)

        self.install("--prefix", self.prefix, success=False)
        self.assertFalse(foreign.is_symlink())
        self.assertEqual(self.invoke(foreign).stdout, "foreign latch-rs\n")
        self.assertFalse(os.path.lexists(foreign.with_name("latch-rs-ctl")))

    def test_refuses_tampered_package(self):
        with (self.package / "README.md").open("ab") as readme:
            readme.write(b"\n")

        self.install("--prefix", self.prefix, success=False)
        self.assert_no_launchers(self.prefix)

    def change_readme(self, package=None):
        package = package or self.package
        readme = package / "README.md"
        readme.write_bytes(readme.read_bytes() + b"\n")
        digest = hashlib.sha256(readme.read_bytes()).hexdigest()
        checksums = package / "SHA256SUMS"
        updated, count = re.subn(
            r"(?m)^[0-9a-f]{64}(?= [ *](?:\./)?README\.md$)",
            digest,
            checksums.read_text(encoding="utf-8"),
        )
        self.assertEqual(count, 1)
        checksums.write_text(updated, encoding="utf-8")

    def test_upgrade_and_rollback_use_package_identity(self):
        self.install("--prefix", self.prefix)
        cli = self.prefix / "bin" / "latch-rs"
        ctl = self.prefix / "bin" / "latch-rs-ctl"
        first_release = self.current_release(self.prefix)
        version = self.json_reply(cli, "--json", "version")["version"]

        self.change_readme()
        self.install("--prefix", self.prefix)
        second_release = self.current_release(self.prefix)
        self.assertNotEqual(second_release, first_release)
        self.assertEqual(self.json_reply(cli, "--json", "version")["version"], version)
        self.assertIn(str(second_release), self.invoke(ctl, "status").stdout)

        self.invoke(ctl, "rollback")
        self.assertEqual(self.current_release(self.prefix), first_release)
        self.assertEqual(self.json_reply(cli, "--json", "version")["version"], version)
        self.assertIn(str(first_release), self.invoke(ctl, "status").stdout)

    def test_failed_switch_preserves_both_release_slots(self):
        self.install("--prefix", self.prefix)
        release_root = self.prefix / "lib/latch-rs"
        ctl = self.prefix / "bin/latch-rs-ctl"
        self.change_readme()
        self.install("--prefix", self.prefix)
        status = self.invoke(ctl, "status").stdout
        inventory = set((release_root / "releases").iterdir())
        env = self.fail_on_path(release_root / "current", "mv")

        self.change_readme()
        failed = self.install("--prefix", self.prefix, env=env, success=False)
        self.assertIn("injected failure", failed.stderr)
        self.assertEqual(self.invoke(ctl, "status").stdout, status)
        self.assertEqual(set((release_root / "releases").iterdir()), inventory)

        failed = self.invoke(ctl, "rollback", env=env, success=False)
        self.assertIn("injected failure", failed.stderr)
        self.assertEqual(self.invoke(ctl, "status").stdout, status)
        self.invoke(ctl, "rollback")
        self.install("--prefix", self.prefix)

    def test_failed_first_install_can_be_retried(self):
        ctl = self.prefix / "bin/latch-rs-ctl"
        release_root = self.prefix / "lib/latch-rs"
        env = self.fail_on_path(ctl, "ln", "mv")
        failed = self.install("--prefix", self.prefix, env=env, success=False)
        self.assertIn("injected failure", failed.stderr)
        self.assert_no_launchers(self.prefix)
        self.assertFalse(os.path.lexists(release_root / "current"))
        self.assertFalse(any((release_root / "releases").iterdir()))
        self.install("--prefix", self.prefix)
        self.invoke(ctl, "status")

    def test_failed_uninstall_preserves_installation_for_retry(self):
        self.install("--prefix", self.prefix)
        self.change_readme()
        self.install("--prefix", self.prefix)
        ctl = self.prefix / "bin/latch-rs-ctl"
        release_root = self.prefix / "lib/latch-rs"
        release = release_root / self.current_release(self.prefix)
        foreign = release / "compat/local-notes.txt"
        foreign.write_text("keep this\n")
        status = self.invoke(ctl, "status").stdout
        previous = (release_root / "previous").resolve(strict=True)
        for path in (release / "compat/latch", previous):
            with self.subTest(path=path):
                env = self.fail_on_path(path, "mv", "unlink")
                failed = self.invoke(ctl, "uninstall", env=env, success=False)
                self.assertIn("injected failure", failed.stderr)
                self.assertEqual(self.invoke(ctl, "status").stdout, status)
                for installed in (release_root / "releases").iterdir():
                    self.invoke(installed / "install.sh", "--verify")
        self.invoke(ctl, "uninstall")
        self.assert_no_launchers(self.prefix)
        self.assertEqual(foreign.read_text(), "keep this\n")

    def test_release_directory_is_private_on_install_and_upgrade(self):
        root = self.prefix / "lib/latch-rs"
        for existing in (False, True):
            with self.subTest(existing=existing):
                if existing:
                    root.chmod(0o2755)
                    self.change_readme()
                self.install("--prefix", self.prefix)
                self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
                self.assert_managed_latch(self.prefix)

    def test_rejected_upgrade_keeps_the_directory_mode(self):
        self.install("--prefix", self.prefix)
        root = self.prefix / "lib/latch-rs"
        root.chmod(0o755)
        launcher = self.prefix / "bin/latch-rs"
        launcher.unlink()
        launcher.symlink_to(self.stable)
        self.change_readme()
        self.install("--prefix", self.prefix, success=False)
        self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o755)

    def test_install_reports_prefix_lock_timeout(self):
        self.prefix.mkdir()
        tools = self.cwd / "tools"
        tools.mkdir()
        flock = tools / "flock"
        flock.write_text(
            "#!/bin/sh\n"
            # Check the production deadline and shorten the test's real wait.
            'if [ "$*" = "-x -w 30 -E 75 9" ]; then\n'
            "    set -- -x -w 0.05 -E 75 9\n"
            "fi\n"
            'exec /usr/bin/flock "$@"\n'
        )
        flock.chmod(0o755)
        env = dict(self.env, PATH=f"{tools}:{self.env['PATH']}")
        fd = os.open(self.prefix, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            result = self.invoke(
                "./install.sh",
                "--prefix",
                self.prefix,
                cwd=self.package,
                env=env,
                success=False,
                timeout=3,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn(f"Another process holds the lock on {self.prefix}", result.stderr)
            self.assertFalse((self.prefix / "bin").exists())
        finally:
            os.close(fd)

    def test_concurrent_installs_keep_two_valid_release_slots(self):
        second = self.cwd / "other-package"
        shutil.copytree(self.release, second)
        self.change_readme(second)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            installs = [
                pool.submit(self.install, "--prefix", self.prefix, package=package)
                for package in (self.package, second)
            ]
            installed = {job.result().stdout.splitlines()[0][10:] for job in installs}
        self.assertEqual(len(installed), 2)
        ctl = self.prefix / "bin/latch-rs-ctl"
        slots = self.invoke(ctl, "status").stdout.splitlines()[:2]
        self.assertEqual({line.split(": ", 1)[1] for line in slots}, installed)
        self.invoke(ctl, "rollback")

    def test_mcp_pins_release_until_disconnect(self):
        self.install("--prefix", self.prefix)
        cli = self.prefix / "bin/latch-rs"
        ctl = self.prefix / "bin/latch-rs-ctl"
        config = self.home / "mcp.json"
        program = {"argv": ["/usr/bin/cat"], "cwd": str(self.cwd)}
        config.write_text(json.dumps({"programs": {"echo": program}}))
        with subprocess.Popen(
            [cli, "mcp", "--config", config],
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as child:
            try:
                child.stdin.write('{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
                child.stdin.flush()
                self.assertTrue(select.select([child.stdout], [], [], 10)[0])
                self.assertEqual(json.loads(child.stdout.readline())["result"], {})
                self.change_readme()
                self.install("--prefix", self.prefix)
                refused = self.invoke(ctl, "uninstall", success=False)
                self.assertIn("MCP server", refused.stderr)
                _, stderr = child.communicate(timeout=10)
                self.assertEqual(child.returncode, 0, stderr)
            finally:
                if child.poll() is None:
                    child.kill()
        self.invoke(ctl, "uninstall")
        self.assert_no_launchers(self.prefix)

    def test_exec_keeps_release_available_until_child_exits(self):
        self.install("--prefix", self.prefix)
        ctl = self.prefix / "bin/latch-rs-ctl"
        command = (
            ctl,
            "exec",
            "scoped",
            "--",
            "sh",
            "-c",
            "echo ready; read line; latch version",
        )
        with subprocess.Popen(
            command,
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as child:
            try:
                ready, _, _ = select.select([child.stdout], [], [], 10)
                self.assertTrue(ready, "scoped shell did not start")
                self.assertEqual(child.stdout.readline(), "ready\n")
                self.change_readme()
                self.install("--prefix", self.prefix)
                refused = self.invoke(ctl, "uninstall", success=False)
                self.assertIn("uses", refused.stderr)
                stdout, stderr = child.communicate("\n", timeout=10)
                self.assertEqual(child.returncode, 0, stderr)
                self.assertRegex(stdout, r"^latch v")
            finally:
                if child.poll() is None:
                    child.kill()
        self.invoke(ctl, "uninstall")
        self.assert_no_launchers(self.prefix)

    def test_exec_closes_release_descriptors_in_child(self):
        self.install("--prefix", self.prefix)
        ctl = self.prefix / "bin/latch-rs-ctl"
        executable = (self.prefix / "bin/latch-rs").resolve(strict=True)
        files = self.invoke(
            ctl,
            "exec",
            "scoped",
            "--",
            "sh",
            "-c",
            'for fd in /proc/$$/fd/*; do readlink "$fd" || :; done',
        ).stdout.splitlines()
        self.assertNotIn(str(executable), files)
        self.assertNotIn(str(self.prefix), files)

    def test_rollback_and_uninstall_keep_running_daemon(self):
        self.install("--prefix", self.prefix)
        cli = self.prefix / "bin/latch-rs"
        ctl = self.prefix / "bin/latch-rs-ctl"
        original = self.current_release(self.prefix)
        self.invoke(ctl, "rollback", success=False)
        self.assertEqual(self.current_release(self.prefix), original)

        def call(*args):
            return self.json_reply(cli, "--json", "--agent", "persist", *args)

        try:
            session = call("run", "--tmux", "cat")["session_id"]
            runtime = Path(call("doctor")["socket"]).parent
            pid = (runtime / "latch.pid").read_text()
            self.change_readme()
            self.install("--prefix", self.prefix)
            upgraded = self.current_release(self.prefix)
            self.assertNotEqual(original, upgraded)
            # The *previous* executable is still in use.
            refused = self.invoke(ctl, "uninstall", success=False)
            self.assertIn("daemon", refused.stderr)
            self.assertEqual(self.current_release(self.prefix), upgraded)
            for message in ("UPGRADED", "RESTORED"):
                call("send", session, message, "--enter")
                self.assertIn(
                    message,
                    call("expect", session, message, "--timeout", "3")["output"],
                )
                self.assertEqual(pid, (runtime / "latch.pid").read_text())
                if message == "UPGRADED":
                    # The old daemon must also be able to spawn fresh helpers.
                    new = call("run", "cat")["session_id"]
                    call("kill", new)
                    self.invoke(ctl, "rollback")
                    self.assertEqual(self.current_release(self.prefix), original)
            call("kill", session)
        finally:
            self.invoke(cli, "--agent", "persist", "stop")
        self.invoke(ctl, "uninstall")
        self.assert_no_launchers(self.prefix)
        self.assert_stable_latch()

    def test_all_project_adapters_without_python(self):
        self.prefix = self.prefix.with_name("owner's prefix")
        self.install("--prefix", self.prefix)
        ctl = self.prefix / "bin/latch-rs-ctl"
        project = self.cwd / "project with spaces"
        project.mkdir()
        tools = self.cwd / "only-cat"
        tools.mkdir()
        (tools / "cat").symlink_to("/bin/cat")
        env = dict(self.env, PATH=str(tools))
        for name in (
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
        ):
            with self.subTest(harness=name):
                self.invoke(ctl, "prepare", name, project)
                adapter = project / ".latch-agents" / name

                def call(*args):
                    return self.json_reply(adapter, *args, env=env)

                doctor = call("doctor")
                self.assertFalse(doctor["python"])
                self.assertTrue(doctor["ready"])
                self.assertTrue(
                    Path(doctor["socket"]).parent.parent.name.startswith(name + "-")
                )
                try:
                    sid = call("run", "cat")["session_id"]
                    call("send", sid, name, "--enter")
                    self.assertIn(
                        name, call("expect", sid, name, "--timeout", "3")["output"]
                    )
                    call("kill", sid)
                finally:
                    call("stop")
        self.invoke(ctl, "prepare", "codex", project)
        guide = project / ".agents/skills/latch-agent/SKILL.md"
        guide.write_text("custom rules")
        self.invoke(ctl, "prepare", "codex", project, success=False)
        self.assertEqual(guide.read_text(), "custom rules")
        self.assert_stable_latch()

    def test_prepare_writes_a_non_ascii_prefix_as_the_locale_does(self):
        prefix = self.cwd / "instalaci\u00f3n"
        env = dict(self.env, LANG="C.UTF-8", LC_ALL="C.UTF-8")
        self.install("--prefix", prefix, env=env)
        project = self.cwd / "project"
        project.mkdir()
        ctl = prefix / "bin/latch-rs-ctl"
        self.invoke(ctl, "prepare", "codex", project, env=env)
        adapter = (project / ".latch-agents/codex").read_text(encoding="utf-8")
        self.assertIn(f"exec {prefix}/bin/latch-rs --json", adapter)
        self.invoke(ctl, "prepare", "codex", project, env=env)

    def test_prepare_rejects_control_characters_in_the_resolved_path(self):
        self.install("--prefix", self.prefix)
        ctl = self.prefix / "bin/latch-rs-ctl"
        for name in ("project\x1b", "project\x7f", "project\u009b", "project\n"):
            with self.subTest(name=name):
                project = self.cwd / name
                project.mkdir()
                alias = self.cwd / "project-link"
                alias.symlink_to(project)
                try:
                    result = self.invoke(ctl, "prepare", "codex", alias, success=False)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("Project path contains control characters", result.stderr)
                    self.assertNotIn(str(project), result.stderr)
                    self.assertEqual(list(project.iterdir()), [])
                finally:
                    alias.unlink()

    def test_rejects_foreign_links_and_incomplete_manifest(self):
        bin_dir = self.prefix / "bin"
        bin_dir.mkdir(parents=True)
        bad = bin_dir / "latch-rs-ctl"
        bad.symlink_to(self.stable)
        self.install("--prefix", self.prefix, success=False)
        self.assertEqual(bad.readlink(), self.stable)
        self.assertFalse((bin_dir / "latch-rs").exists())
        manifest = self.package / "SHA256SUMS"
        manifest.write_text(
            "".join(manifest.read_text().splitlines(keepends=True)[:-1])
        )
        self.install(success=False)
        self.assert_no_launchers(self.default_prefix)
        self.assert_stable_latch()

    def test_free_prefix_gets_latch_and_uninstall_removes_it(self):
        installed = self.install("--prefix", self.prefix)
        self.assertEqual(installed.stderr, "")
        self.assertIn("bin/latch --json doctor", installed.stdout)
        self.assert_managed_latch(self.prefix)
        ctl = self.prefix / "bin/latch-rs-ctl"
        self.assertIn("Latch command: managed\n", self.invoke(ctl, "status").stdout)
        self.invoke(ctl, "uninstall")
        self.assertEqual(list((self.prefix / "bin").iterdir()), [])

    def test_foreign_latch_never_blocks_the_manager(self):
        bin_dir = self.prefix / "bin"
        bin_dir.mkdir(parents=True)
        foreign = bin_dir / "latch"
        ctl = bin_dir / "latch-rs-ctl"

        def link(target):
            return lambda: foreign.symlink_to(target)

        def snapshot():
            info = foreign.lstat()
            content = (
                os.readlink(foreign)
                if foreign.is_symlink()
                else foreign.read_bytes()
                if foreign.is_file()
                else None
            )
            return info.st_ino, info.st_mode, info.st_mtime_ns, content

        cases = {
            "file": lambda: foreign.write_text("#!/bin/sh\necho foreign\n"),
            "link": link(self.stable),
            "dangling link": link("missing-target"),
            "sibling launcher": link("latch-rs"),
            "directory": foreign.mkdir,
        }
        for name, create in cases.items():
            with self.subTest(kind=name):
                create()
                before = snapshot()
                for _ in range(2):
                    installed = self.install("--prefix", self.prefix)
                    self.assertIn("Did not install latch", installed.stderr)
                    self.assertIn("bin/latch-rs --json doctor", installed.stdout)
                    self.change_readme()
                self.assertIn(
                    "Latch command: unmanaged\n", self.invoke(ctl, "status").stdout
                )
                scoped = self.invoke(ctl, "exec", "scoped", "--", "latch", "version")
                self.assertRegex(scoped.stdout, r"^latch v")
                self.invoke(ctl, "rollback")
                self.invoke(ctl, "uninstall")
                self.assertEqual(list(bin_dir.iterdir()), [foreign])
                self.assertEqual(snapshot(), before)
                if name == "directory":
                    foreign.rmdir()
                else:
                    foreign.unlink()

    def install_release_without_latch(self):
        previous = os.environ.get("LATCH_PREVIOUS_PACKAGE")
        if previous:
            self.install("--prefix", self.prefix, package=Path(previous).resolve())
        else:
            self.install("--prefix", self.prefix)
            (self.prefix / "bin/latch").unlink()
            self.change_readme()
        self.assertFalse(os.path.lexists(self.prefix / "bin/latch"))
        return self.current_release(self.prefix)

    def test_upgrade_adds_latch_and_rollback_keeps_it(self):
        original = self.install_release_without_latch()
        ctl = self.prefix / "bin/latch-rs-ctl"
        self.install("--prefix", self.prefix)
        upgraded = self.current_release(self.prefix)
        self.assertNotEqual(upgraded, original)
        self.assert_managed_latch(self.prefix)
        self.json_reply(self.prefix / "bin/latch-rs", "--json", "version")
        self.invoke(ctl, "status")

        self.invoke(ctl, "rollback")
        self.assertEqual(self.current_release(self.prefix), original)
        self.assertEqual(
            (self.prefix / "bin/latch").resolve(strict=True),
            (self.prefix / "lib/latch-rs" / original / "latch-rs").resolve(),
        )
        self.invoke(self.prefix / "bin/latch", "version")
        self.invoke(ctl, "rollback")
        self.assertEqual(self.current_release(self.prefix), upgraded)
        self.invoke(ctl, "uninstall")
        self.assert_no_launchers(self.prefix)

    def test_failed_activation_restores_latch(self):
        original = self.install_release_without_latch()
        root = self.prefix / "lib/latch-rs"
        latch = self.prefix / "bin/latch"
        for path in (latch, root / "current"):
            with self.subTest(path=path.name, latch="missing"):
                env = self.fail_on_path(path, "ln", "mv")
                failed = self.install("--prefix", self.prefix, env=env, success=False)
                self.assertIn("injected failure", failed.stderr)
                self.assertFalse(os.path.lexists(latch))
                self.assertEqual(self.current_release(self.prefix), original)
                self.assertFalse(os.path.lexists(root / "previous"))
                self.invoke(self.prefix / "bin/latch-rs-ctl", "status")

        self.install("--prefix", self.prefix)
        current = self.current_release(self.prefix)
        self.change_readme()
        env = self.fail_on_path(root / "current", "mv")
        self.install("--prefix", self.prefix, env=env, success=False)
        self.assertEqual(self.current_release(self.prefix), current)
        self.assert_managed_latch(self.prefix)

    def test_failed_uninstall_restores_latch(self):
        self.install("--prefix", self.prefix)
        ctl = self.prefix / "bin/latch-rs-ctl"
        for path in (self.prefix / "bin/latch", self.prefix / "lib/latch-rs/current"):
            with self.subTest(path=path.name):
                env = self.fail_on_path(path, "mv")
                failed = self.invoke(ctl, "uninstall", env=env, success=False)
                self.assertIn("injected failure", failed.stderr)
                self.assert_managed_latch(self.prefix)
                self.invoke(ctl, "status")
        self.invoke(ctl, "uninstall")
        self.assert_no_launchers(self.prefix)

    def test_checkout_scripts_install_and_remove_the_static_package(self):
        # A stub replaces only the Cargo build. It archives the release under test.
        checkout = self.cwd / "checkout copy"
        (checkout / "scripts").mkdir(parents=True)
        (checkout / "rust/dist").mkdir(parents=True)
        for name in ("install.sh", "uninstall.sh"):
            shutil.copy2(CHECKOUT / name, checkout / name)
        build = checkout / "scripts/package-rust.sh"
        build.write_text(
            "#!/bin/sh\nset -e\n"
            '[ "$*" = static ]\n'
            f"tar -czf rust/dist/package.tar.gz -C '{self.package.parent}' package\n"
            "echo Package verified\necho Built rust/dist/package.tar.gz\n"
        )
        tools = self.cwd / "tools"
        tools.mkdir()
        cargo = tools / "cargo"
        cargo.write_text("#!/bin/sh\nexit 1\n")
        for path in (build, cargo):
            path.chmod(0o755)
        env = dict(self.env, PATH=f"{tools}:{self.env['PATH']}")
        installer, remover = checkout / "install.sh", checkout / "uninstall.sh"
        runtime = self.home / ".latch-rs/keep"
        runtime.mkdir(parents=True)

        self.invoke(installer, "--prefix", env=env, success=False)
        # Relative prefixes resolve from the caller's directory.
        installed = self.invoke(installer, "--prefix", "relative prefix", env=env)
        self.assertIn("first in PATH", installed.stderr)
        prefix = self.cwd / "relative prefix"
        self.assert_managed_latch(prefix)
        self.assertEqual(
            [path.name for path in (checkout / "rust/dist").iterdir()],
            ["package.tar.gz"],
        )
        self.invoke(remover, "--prefix", prefix)
        self.assert_no_launchers(prefix)
        self.invoke(remover, "--prefix", prefix, success=False)

        installed = self.invoke(installer, env=env)
        self.assertIn("Did not install latch", installed.stderr)
        self.assert_stable_latch()
        self.invoke(remover)
        self.assert_no_launchers(self.default_prefix)
        self.assert_stable_latch()
        self.assertTrue(runtime.is_dir())

    @unittest.skipUnless(shutil.which("cargo"), "Needs Cargo")
    def test_package_installs_its_own_skill(self):
        binary = self.release / "latch-rs"
        self.invoke(binary, "skill", "install", "claude", "--user")
        copy = self.home / ".claude/skills/latch/SKILL.md"
        self.assertEqual(
            copy.read_bytes(), (CHECKOUT / "skills/latch/SKILL.md").read_bytes()
        )

    def test_notices_cover_every_dependency(self):
        if (self.package / "VERSION").read_text().strip() != self.checkout_version():
            self.skipTest("The package is from another version")
        target = (self.package / "TARGET").read_text().strip().rpartition("-")[0]
        metadata = json.loads(
            subprocess.check_output(
                ["cargo", "metadata", "--locked", "--offline", "--format-version=1"]
                + ["--filter-platform", target],
                cwd=CHECKOUT / "rust",
            )
        )
        resolved = {node["id"] for node in metadata["resolve"]["nodes"]}
        packages = [
            package
            for package in metadata["packages"]
            if package["id"] in resolved and package["source"]
        ]
        self.assertTrue(packages)
        notices = (self.package / "THIRD_PARTY_NOTICES.txt").read_text(encoding="utf-8")
        for package in packages:
            with self.subTest(package=package["name"], version=package["version"]):
                heading = (
                    f"\n{package['name']} {package['version']}\n"
                    f"SPDX-License-Identifier: {package['license'] or 'Not specified'}\n"
                    "--- "
                )
                self.assertEqual(notices.count(heading), 1)

    @unittest.skipUnless(shutil.which("cargo"), "Needs Cargo")
    def test_real_build_and_install_without_python(self):
        # Compile once per run, for the variant that install.sh builds.
        if not (self.package / "TARGET").read_text().strip().endswith("-static"):
            self.skipTest("install.sh builds the static package")
        target = CHECKOUT / "rust/target"
        target.mkdir(exist_ok=True)
        workspace = tempfile.TemporaryDirectory(prefix="latch-build-", dir=target)
        self.addCleanup(workspace.cleanup)
        build_dir = Path(workspace.name)
        checkout = build_dir / "checkout"
        files = subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=CHECKOUT,
            text=True,
        )
        for name in filter(None, files.split("\0")):
            if (CHECKOUT / name).is_file():
                (checkout / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(CHECKOUT / name, checkout / name)
        tools = build_dir / "no-python"
        tools.mkdir()
        calls = tools / "calls"
        for name in ("python", "python3"):
            (tools / name).write_text(f"#!/bin/sh\necho {name} >> '{calls}'\nexit 1\n")
            (tools / name).chmod(0o755)
        cargo = Path(shutil.which("cargo")).parent
        env = dict(
            self.env,
            PATH=f"{tools}:{cargo}:/usr/bin:/bin",
            CARGO_HOME=os.environ.get("CARGO_HOME", str(Path.home() / ".cargo")),
            RUSTUP_HOME=os.environ.get("RUSTUP_HOME", str(Path.home() / ".rustup")),
            CARGO_NET_OFFLINE="true",
        )
        self.invoke(
            checkout / "install.sh",
            "--prefix",
            self.prefix,
            cwd=checkout,
            env=env,
            timeout=600,
        )
        self.assertFalse(calls.exists())
        self.assertEqual(
            self.invoke(self.prefix / "bin/latch", "version").stdout,
            f"latch v{self.checkout_version()}\n",
        )


if __name__ == "__main__":
    unittest.main()
