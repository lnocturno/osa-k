"""Exercise checkpatch sources in an isolated checkout."""

import json
import unittest

from .fixture import (
    CHECKPATCH,
    CLEAN_TOTAL,
    ECHO_PATCH,
    CheckpatchScanCase,
)


class CheckpatchScanSourcesTest(CheckpatchScanCase):
    def test_scan_excludes_present_and_absent_submodules(self):
        self.add_gitlink("src/vendor")
        self.add_gitlink("src/absent", present=False)
        result = self.run_driver("checkpatch",
                                  env=dict(self.env, FIXTURE_STATUS="1"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        arguments = json.loads(self.calls.read_text().splitlines()[0])
        self.assertIn("src/core/sample.c", arguments)
        self.assertNotIn(str(self.root / "src/vendor"), arguments)
        self.assertNotIn(str(self.root / "src/absent"), arguments)

    def test_ignored_absolute_directory_roots_are_excluded(self):
        directory = self.root / "src/vendor"
        directory.mkdir()
        source = self.root / "src/vendor-other.c"
        source.write_text(self.source.read_text())
        for suffix in ("", "/"):
            with self.subTest(suffix=suffix):
                self.calls.unlink(missing_ok=True)
                result = self.run_driver(
                    "checkpatch", str(directory) + suffix, source,
                    env=dict(self.env, FIXTURE_STATUS="1"),
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                arguments = json.loads(self.calls.read_text().splitlines()[0])
                self.assertNotIn(str(directory) + suffix, arguments)
                self.assertIn(str(source), arguments)

    def test_scan_vendor_override_checks_tracked_submodule_files(self):
        vendor = self.root / "src/vendor"
        vendor.mkdir()
        self.git("-C", str(vendor), "init", "-q", "--template=")
        (vendor / "vendor.c").write_text(self.source.read_text())
        self.git("-C", str(vendor), "add", "vendor.c")
        self.git("-C", str(vendor), "commit", "-q", "-m", "submodule fixture")
        for include in ("0", "1"):
            with self.subTest(include=include):
                self.calls.unlink(missing_ok=True)
                result = self.run_driver(
                    "checkpatch",
                    env=dict(self.env, FIXTURE_STATUS="0", INCLUDE_VENDOR=include),
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                arguments = json.loads(self.calls.read_text().splitlines()[0])
                self.assertEqual("src/vendor/vendor.c" in arguments, include == "1")

    def test_patch_content_cannot_change_vendor_scope(self):
        patch = ("diff --git a/src/sample.c b/src/sample.c\n"
                 "--- a/src/sample.c\n+++ b/src/sample.c\n@@ -1 +1 @@\n"
                 "--- a/src/vendor/not-a-file-marker\n"
                 "+++ b/src/vendor/not-a-file-marker\n")
        self.executable(self.bin / "checkpatch.pl", ECHO_PATCH)
        result = self.run_driver("checkpatch", "-", input=patch)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / ".osa-k/checkpatch.out").read_text(), patch + CLEAN_TOTAL)

    def test_low_level_stdin_preserves_plain_patch(self):
        patch = ("--- a/src/vendor/vendor.c\n+++ b/src/vendor/vendor.c\n"
                 "@@ -1 +1 @@\n-old\n+new\n")
        self.executable(self.bin / "checkpatch.pl", ECHO_PATCH)
        result = self.run_driver("checkpatch", "-", input=patch)
        self.assertEqual(result.returncode, 0)
        self.assertEqual((self.root / ".osa-k/checkpatch.out").read_text(), patch + CLEAN_TOTAL)

    def test_low_level_stdin_preserves_all_patch_bytes(self):
        patch = ("Subject: fixture\n\n"
                 "diff --git a/src/core/name with spaces.c b/src/core/name with spaces.c\n"
                 "--- a/src/core/name with spaces.c\n+++ b/src/core/name with spaces.c\n"
                 "@@ -1 +1 @@\n-old\n+new\n")
        vendor = ("diff --git a/src/vendor b/src/vendor\nindex abc..def 160000\n"
                "--- a/src/vendor\n+++ b/src/vendor\n@@ -1 +1 @@\n"
                "-Subproject commit abc\n+Subproject commit def\n")
        self.executable(self.bin / "checkpatch.pl", ECHO_PATCH)
        result = self.run_driver("checkpatch", "-", input=patch + vendor)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / ".osa-k/checkpatch.out").read_text(), patch + vendor + CLEAN_TOTAL)
        result = self.run_driver("checkpatch", "-", input=vendor)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / ".osa-k/checkpatch.out").read_text(), vendor + CLEAN_TOTAL)

    @unittest.skipUnless(CHECKPATCH.is_file(), "kernel checkpatch.pl is not installed")
    def test_real_checkpatch_checks_files_after_submodule_and_preserves_failure(self):
        self.source.write_text("int before(int value) {return value+1;}\n")
        after = self.root / "src/zz_after.c"
        after.write_text("int after(int value) {return value+2;}\n")
        self.commit_source("add source after submodule")
        self.add_gitlink("src/vendor")
        self.add_gitlink("src/third_party")
        env = dict(self.env, CHECKPATCH_PATH=str(CHECKPATCH.parent))
        for args in ((self.source, self.root / "src/vendor", after), ()):
            with self.subTest(args=args):
                result = self.run_driver("checkpatch", *args, env=env)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                output = (self.root / ".osa-k/checkpatch.out").read_text()
                prefix = str(self.root) + "/" if args else ""
                self.assertIn(f"FILE: {prefix}src/core/sample.c:", output)
                self.assertIn(f"FILE: {prefix}src/zz_after.c:", output)
                self.assertNotIn("No such file or directory", result.stderr)

    @unittest.skipUnless(CHECKPATCH.is_file(), "kernel checkpatch.pl is not installed")
    def test_real_checkpatch_cannot_accept_an_unreadable_selected_file(self):
        missing = self.source.with_name("missing.c")
        result = self.run_driver(
            "checkpatch", missing,
            env=dict(self.env, CHECKPATCH_PATH=str(CHECKPATCH.parent)))
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        raw = self.root / ".osa-k/checkpatch.out"
        self.assertIn("No such file or directory", raw.read_text())

    def test_scan_preserves_status_and_prints_summary(self):
        for status in (0, 1, 2):
            with self.subTest(status=status):
                result = self.run_driver(
                    "checkpatch",
                    env=dict(self.env, FIXTURE_STATUS=str(status)), cwd=self.bin,
                )
                self.assertFalse((self.bin / "checkpatch.out").exists())
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                self.assertIn(f"{int(status == 1)} active errors / 0 warnings / 0 checks",
                              result.stdout)
                if status == 1:
                    self.assertIn("1 error: [unclassified]", result.stdout)
                    self.assertIn("ERROR: fixture error", result.stdout)
                    self.assertIn("ERROR: fixture error",
                                  (self.root / ".osa-k/checkpatch.out").read_text())
                elif status == 2:
                    self.assertIn("fixture checker failure",
                                  (self.root / ".osa-k/checkpatch.out").read_text())

    def test_scan_groups_findings_and_always_prints_active_native_context(self):
        diagnostic = ("WARNING:SPACING: fixture spacing\n"
                      "#1: FILE: src/core/sample.c:1:\n+int value;\n")
        self.executable(self.bin / "checkpatch.pl", "import sys\n"
                        + f"sys.stdout.write({diagnostic!r})\nsys.exit(1)\n")
        for verbose in ("0", "1"):
            result = self.run_driver("checkpatch", env=dict(self.env, V=verbose))
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            summary = (self.root / ".osa-k/checkpatch.summary.log").read_text()
            self.assertIn("1 warning: [SPACING]", summary)
            self.assertIn(diagnostic, summary)
            self.assertIn(summary, result.stdout)
            log = self.root / ".osa-k/checkpatch.out"
            self.assertEqual(log.read_text(), diagnostic)
