"""Replay only a pinned selection using the caller's checkout and tool."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from tests.fixtures.managed import ManagedProject
from tests.fixtures.project import KIT


class Replay(ManagedProject):
    def commit(self, root):
        subprocess.run(["git", "add", "."], cwd=root, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                        "commit", "-qm", "Fixture"], cwd=root, check=True)

    def setUp(self):
        super().setUp()
        # A self-test can run from a source archive or a modified working tree.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        kit = Path(temp.name)
        shutil.copytree(KIT / "osa_k", kit / "osa_k", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(KIT / "osa-k", kit / "osa-k")
        subprocess.run(["git", "init", "-q"], cwd=kit, check=True)
        self.commit(kit)
        self.kit = kit / "osa-k"
        self.env["PYTHONPATH"] = str(kit)
        (self.root / "build").mkdir()
        (self.root / "build/tracked").touch()
        self.commit(self.root)
        (self.root / "src/unit.c").write_text("int value;\n")
        self.commit(self.root)
        scripts = Path(self.enterContext(tempfile.TemporaryDirectory())) / "scripts"
        scripts.mkdir(parents=True)
        self.env["CHECKPATCH_PATH"] = str(scripts)
        self.executable(scripts / "checkpatch.pl", """
            import os, sys
            print("src/unit.c has no obvious style problems and is ready for submission.")
            if os.getenv("EXTRA"):
                print("CHECK:STYLE: test\\n#1: FILE: src/unit.c:1:\\n+int value;\\n")
                print("total: 0 errors, 0 warnings, 1 checks, 1 lines checked")
                sys.exit(1)
            print("total: 0 errors, 0 warnings, 0 checks, 1 lines checked")
        """)
        docs = scripts.parent / "Documentation/dev-tools"
        docs.mkdir(parents=True)
        (docs / "checkpatch.rst").touch()
        (scripts / "const_structs.checkpatch").touch()
        self.type_macros = scripts / "type_macros.checkpatch"
        self.type_macros.write_text("FIXTURE_DATA\n")
        self.dictionary = scripts / "spelling.txt"
        self.dictionary.touch()

    def command(self, action, *options, status=0):
        proc = subprocess.run([sys.executable, "-B", self.kit, action, "checkpatch",
                               "--root", self.root, "--config-dir", "settings", *options],
                              cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, status, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        return proc.stdout + proc.stderr

    def report(self, *args, status=0):
        existing = set(self.logs.glob("reports/run-*/reports/checkpatch"))
        self.command("run", *args, status=status)
        directory, = set(self.logs.glob("reports/run-*/reports/checkpatch")) - existing
        return directory

    def test_replay_does_not_create_another_checks_missing_root(self):
        manifest = self.root / "settings/project.json"
        project = json.loads(manifest.read_text())
        project["scopes"]["module"] = [".osa-k/reports"]
        manifest.write_text(json.dumps(project))
        self.commit(self.root)
        external = Path(self.enterContext(tempfile.TemporaryDirectory())) / "run"
        self.command("run", "--run-dir", external)
        output = self.command("replay", "--run", external, status=2)
        self.assertIn("would create a missing source root", output)
        self.assertFalse(self.logs.exists())

    def test_only_generated_reports_are_ignored(self):
        directory = self.report()
        for _ in range(2):
            before = set(self.logs.glob("reports/run-*/result.json"))
            self.assertIn("Replay matched", self.command("replay", "--run", directory.parents[1]))
            result, = set(self.logs.glob("reports/run-*/result.json")) - before
            planning = json.loads(result.read_bytes())["timing"]["planning"]
            self.assertEqual(set(planning), {"wall_seconds", "cpu_seconds"})
        self.assertEqual(subprocess.check_output(["git", "status", "--porcelain"], cwd=self.root), b"")
        for path in (self.logs / "user-file", self.root / "build/tracked"):
            path.write_text("changed")
            self.assertIn("project_info_worktree", self.command("replay", "--run", directory.parents[1], status=2))
            if path.name == "user-file":
                path.unlink()

    def test_only_an_unambiguous_base_can_reach_the_worker(self):
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

        git("branch", "release", "HEAD~")
        git("tag", "release", "HEAD~")
        commit = git("rev-parse", "HEAD~")
        for option in ("--base", "--commits"):
            for ref in ("release", "nonexistent"):
                directory = self.report(option, ref, status=2)
                self.assertFalse((directory / "request.json").exists())
                self.assertIn("Cannot resolve comparison base", (directory / "summary.log").read_text())
            for ref in ("refs/heads/release", "refs/tags/release", commit):
                directory = self.report(option, ref)
                run = json.loads((directory / "run.json").read_bytes())
                self.assertEqual(run["selection"]["base"], commit)
                self.assertIn("Replay matched", self.command("replay", "--run", directory.parents[1]))

    def test_replay_preserves_findings_and_never_uses_saved_commands(self):
        self.env["EXTRA"] = "1"
        directory = self.report(status=1)
        path = directory / "run.json"
        data = json.loads(path.read_bytes())
        data["command"] = ["false"]
        data["tool"]["binary"] = "/missing"
        path.write_text(json.dumps(data))
        index = directory.parents[1] / "result.json"
        record = json.loads(index.read_bytes())
        import hashlib
        record["reports"][0]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        index.write_text(json.dumps(record))
        saved = path.read_bytes()
        self.assertIn("Replay matched", self.command("replay", "--run", directory.parents[1], status=1))
        self.assertEqual(path.read_bytes(), saved)
        del self.env["EXTRA"]
        self.assertIn("Replay differs", self.command("replay", "--run", directory.parents[1], status=2))

    def test_replay_requires_the_original_type_macros(self):
        run = self.report().parents[1]
        self.type_macros.write_text("FIXTURE_VARIANT\n")
        self.assertIn("data_sha256", self.command("replay", "--run", run, status=2))
        self.type_macros.unlink()
        self.assertIn("tool_data", self.command("replay", "--run", run, status=2))

    def test_replay_uses_resolved_base_and_rejects_input_changes(self):
        directory = self.report("--base", "HEAD~1")
        self.assertIn("Replay matched", self.command("replay", "--run", directory.parents[1]))
        self.env["INCLUDE_VENDOR"] = "1"
        self.assertIn("scope_environment", self.command("replay", "--run", directory.parents[1], status=2))
        del self.env["INCLUDE_VENDOR"]
        self.dictionary.write_text("changed")
        self.assertIn("data_sha256", self.command("replay", "--run", directory.parents[1], status=2))
        self.dictionary.write_text("")
        (self.root / "src/unit.c").write_text("int different;\n")
        self.assertIn("project_info_worktree", self.command("replay", "--run", directory.parents[1], status=2))
        self.assertEqual(len(list(self.logs.glob("reports/run-*/reports/checkpatch"))), 2)
