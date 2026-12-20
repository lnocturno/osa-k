"""Exercise checkpatch scope in an isolated checkout."""

import json

from .fixture import (
    ECHO_PATCH,
    GIT,
    CheckpatchScanCase,
)


class CheckpatchScanScopeTest(CheckpatchScanCase):
    def test_scan_passes_a_leading_dash_as_a_file(self):
        manifest = self.isolated_settings() / "project.json"
        project = json.loads(manifest.read_bytes())
        project["scopes"]["sources"] = ["."]
        manifest.write_text(json.dumps(project))
        (self.root / "-unit.c").write_text("int value;\n")
        self.git("add", "--", "-unit.c")
        result = self.run_driver("checkpatch", env=dict(self.env, FIXTURE_STATUS="0"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("./-unit.c", json.loads(self.calls.read_text().splitlines()[0]))

    def test_scan_preserves_spaces_and_excludes_generated_sources(self):
        spaced = self.root / "src/core/name with spaces.c"
        generated = self.root / "src/fixture.mod.c"
        spaced.write_text(self.source.read_text())
        generated.write_text(self.source.read_text())
        self.commit_source("add source path fixtures")
        result = self.run_driver("checkpatch",
                                  env=dict(self.env, FIXTURE_STATUS="0"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        arguments = json.loads(self.calls.read_text().splitlines()[0])
        self.assertIn("src/core/name with spaces.c", arguments)
        self.assertNotIn("src/fixture.mod.c", arguments)

    def test_source_scope_matches_full_selected_and_patch_modes(self):
        kept = ["userspace/reader/new.c", "userspace/writer/main.c", "userspace/include/shared.h",
                "src/compat/wrapper.h", "src/core/kunit/test.c"]
        ignored = ["userspace/extra/helper.test.c", "userspace/extra/loader.c", "userspace/examples/demo.c",
                   "scripts/fixture.c", "test/fixture.c", "build/fixture.c", "outside.c",
                   "src/generated.mod.c", "src/vendor/vendor.c"]
        for name in kept + ignored:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("int fixture(void);\n")
            self.git("add", name)
        deleted = self.source.with_name("deleted.c")
        deleted.write_text("int deleted(void);\n")
        self.git("add", str(deleted))
        deleted.unlink()
        self.source.with_name("scratch.c").write_text("int scratch(void);\n")
        result = self.run_driver("checkpatch",
                                  env=dict(self.env, FIXTURE_STATUS="0"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        arguments = json.loads(self.calls.read_text().splitlines()[0])
        actual = [arg for arg in arguments if arg.endswith((".c", ".h"))]
        self.assertCountEqual(actual, kept + ["src/core/sample.c"])
        self.calls.unlink()
        result = self.run_driver("checkpatch", *ignored,
                                  env=dict(self.env, FIXTURE_STATUS="2"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())
        self.executable(self.bin / "checkpatch.pl", ECHO_PATCH)
        result = self.run_driver("checkpatch", "--base", "HEAD")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        raw = (self.root / ".osa-k/checkpatch.out").read_text()
        for name in kept:
            self.assertIn("+++ b/" + name, raw)
        for name in ignored:
            self.assertNotIn("+++ b/" + name, raw)
        # A vendor opt-in must not re-enable unrelated source trees.
        result = self.run_driver("checkpatch", "--base", "HEAD",
                                  env=dict(self.env, INCLUDE_VENDOR="1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        raw = (self.root / ".osa-k/checkpatch.out").read_text()
        self.assertIn("+++ b/src/vendor/vendor.c", raw)
        self.assertNotIn("+++ b/userspace/extra/loader.c", raw)

    def test_diff_checks_each_rename_side_with_git_path_selection(self):
        ignored = self.root / "userspace/extra/old.c"
        ignored.parent.mkdir(parents=True)
        ignored.write_text("int before(void);\n")
        self.git("add", "userspace")
        self.git("commit", "-q", "-m", "add excluded source")
        kept = self.root / "userspace/reader/new.c"
        self.git("mv", str(ignored), str(kept))
        self.executable(self.bin / "checkpatch.pl", ECHO_PATCH)
        result = self.run_driver("checkpatch", "--base", "HEAD")
        self.assertEqual(result.returncode, 0, result.stderr)
        raw = (self.root / ".osa-k/checkpatch.out").read_text()
        self.assertIn("+++ b/userspace/reader/new.c", raw)
        self.assertNotIn("userspace/extra/old.c", raw)

    def test_custom_ignore_applies_to_full_and_diff_scans(self):
        kept = self.root / "userspace/reader/main.c"
        kept.write_text("int kept(void);\n")
        self.git("add", "userspace")
        self.source.write_text("int changed(void);\n")
        env = dict(self.env, SAMPLE_EXCLUDE_DIRS="src/core", FIXTURE_STATUS="0")
        result = self.run_driver("checkpatch", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        arguments = json.loads(self.calls.read_text().splitlines()[0])
        self.assertIn("userspace/reader/main.c", arguments)
        self.assertNotIn("src/core/sample.c", arguments)
        self.executable(self.bin / "checkpatch.pl", ECHO_PATCH)
        result = self.run_driver("checkpatch", "--base", "HEAD", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        raw = (self.root / ".osa-k/checkpatch.out").read_text()
        self.assertIn("+++ b/userspace/reader/main.c", raw)
        self.assertNotIn("src/core/sample.c", raw)

    def test_scan_reports_enumeration_failure(self):
        self.env["FIXTURE_GIT"] = GIT
        self.executable(self.bin / "git", """
import os
import sys
if "ls-files" in sys.argv:
    sys.exit(2)
os.execv(os.environ["FIXTURE_GIT"], [os.environ["FIXTURE_GIT"], *sys.argv[1:]])
""")
        result = self.run_driver("checkpatch",
                                  env=dict(self.env, FIXTURE_STATUS="0"))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.calls.exists())
        self.assertNotIn("0 errors", result.stdout)

    def test_requested_vendor_requires_initialized_submodule(self):
        self.add_gitlink("src/vendor", present=False)
        result = self.run_driver("checkpatch",
                                  env=dict(self.env, INCLUDE_VENDOR="1"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires an initialized", result.stderr)
        self.assertFalse(self.calls.exists())
