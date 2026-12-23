"""Exercise checkpatch commits behavior in temporary sample repositories."""

import json
import shutil

from tests.fixtures.checkpatch import stub
from tests.fixtures.driver import DriverTest

GIT = shutil.which("git")


class CheckpatchCommitsTest(DriverTest):

    def setUp(self):
        super().setUp()
        self.init_repository()
        self.base = self.git("rev-parse", "HEAD")
        stub(self.bin, """
import json
import os
import sys

patch = sys.stdin.read()
subject = next((line for line in patch.splitlines() if line.startswith("Subject:")), "")
with open(os.environ["FIXTURE_CALLS"], "a") as calls:
    calls.write(json.dumps(subject) + "\\n")
emit()
sys.exit(1 if "fixture failure" in subject else 0)
""")

    def add_commit(self, message):
        self.source.write_text(self.source.read_text() + f"/* {message} */\n")
        self.commit_source(message)

    def test_all_clean_commits_succeed(self):
        self.add_commit("first clean fixture")
        self.add_commit("second clean fixture")
        result = self.run_driver("checkpatch", "--commits", self.base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.calls.read_text().splitlines()), 2)

    def test_patch_selection_uses_the_callers_git(self):
        self.add_commit("visible change")
        wrapper = self.root / "tools/git"
        self.executable(wrapper, """
            from pathlib import Path
            Path(__file__).with_suffix(".called").touch()
        """)
        env = dict(self.env, PATH="tools:" + self.env["PATH"])
        for directory in ("caller", "job:1"):
            caller = self.root / directory
            caller.mkdir()
            for mode in ("--commits", "--base"):
                with self.subTest(directory=directory, mode=mode):
                    self.calls.unlink(missing_ok=True)
                    result = self.run_driver("checkpatch", mode, self.base, env=env, cwd=caller)
                    self.assertFalse(wrapper.with_suffix(".called").exists())
                    if ":" in directory:
                        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                        self.assertIn("relative PATH", result.stderr)
                        self.assertFalse(self.calls.exists())
                    else:
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertIn("Completed patches: 1/1", result.stdout)
                        self.assertEqual(len(self.calls.read_text().splitlines()), 1)

    def test_failed_check_does_not_hide_failure_or_skip_later_commits(self):
        self.add_commit("clean fixture")
        self.add_commit("fixture failure")
        result = self.run_driver("checkpatch", "--commits", self.base)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        subjects = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(len(subjects), 2)
        self.assertIn("fixture failure", subjects[0])
        self.assertIn("clean fixture", subjects[1])

    def test_vendor_only_commit_is_skipped_without_checking_an_ancestor(self):
        self.add_commit("first-party fixture")
        source = self.root / "src/vendor/sample.c"
        source.parent.mkdir()
        source.write_text("/* Vendor fixture */\n")
        self.commit_source("Vendor fixture")
        for include in ("0", "1"):
            with self.subTest(include=include):
                self.calls.unlink(missing_ok=True)
                result = self.run_driver("checkpatch", "--commits", self.base,
                                          env=dict(self.env, INCLUDE_VENDOR=include))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                subjects = self.calls.read_text().splitlines()
                self.assertEqual(len(subjects), 2 if include == "1" else 1)
                self.assertEqual(any("Vendor fixture" in row for row in subjects), include == "1")

    def test_patch_generation_failure_is_reported(self):
        self.add_commit("clean fixture")
        self.env["FIXTURE_GIT"] = GIT
        self.executable(self.bin / "git", """
import os
import sys

if "format-patch" in sys.argv[1:]:
    sys.exit(2)
os.execv(os.environ["FIXTURE_GIT"], [os.environ["FIXTURE_GIT"], *sys.argv[1:]])
""")
        result = self.run_driver("checkpatch", "--commits", self.base)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
