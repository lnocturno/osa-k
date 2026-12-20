"""Exercise cppcheck selection in an isolated checkout."""

import json
import os
from pathlib import Path

from tests.requirements import requires_cppcheck
from .fixture import DRIVER, CppcheckCase


class CppcheckSelectionTest(CppcheckCase):
    def test_src_relative_path_from_another_directory(self):
        result = self.run_driver(DRIVER, "src/core/sample.c", cwd=self.bin)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.adapted()[0]["file"], str(self.source))

    @requires_cppcheck()
    def test_real_cppcheck_reads_repository_relative_source(self):
        env = dict(self.env, PATH=os.environ["PATH"])
        result = self.run_driver(DRIVER, "src/core/sample.c", env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log = (self.root / ".osa-k/cppcheck.log").read_text()
        self.assertIn(f"Checking {self.source}", log)
        self.assertNotIn("could not find or open", log)

    def test_paths_with_spaces_and_globs_reach_cppcheck_intact(self):
        source = self.source.with_name("sample [a].c")
        self.source.rename(source)
        self.init_repository()
        source.write_text(source.read_text() + "/* Changed source. */\n")
        diagnostic = "src/core/sample [a].c:1: warning: fixture diagnostic"
        for script, args in ((DRIVER, ()),
                             (DRIVER, ("src/core/sample [a].c",))):
            with self.subTest(script=script, args=args):
                result = self.run_driver(
                    script, *args, env=dict(self.env, FIXTURE_DIAGNOSTIC=diagnostic),
                    cwd=self.root.parent,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                arguments = json.loads(self.calls.read_text().splitlines()[-1])
                self.assertNotIn(f"--suppress=*:{self.root}/src/vendor/**", arguments)
                self.assertIn(str(self.root / "src/include"), self.adapted()[0]["arguments"])
                self.assertIn(diagnostic, self.read_log())

    @requires_cppcheck()
    def test_real_cppcheck_full_and_selected_with_spaced_checkout(self):
        self.init_repository()
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        env = dict(self.env, PATH=os.environ["PATH"])
        for script, args in ((DRIVER, ()), (DRIVER, ("src/core/sample.c",))):
            with self.subTest(script=script):
                result = self.run_driver(script, *args, env=env, cwd=self.root.parent)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                log = (self.root / ".osa-k/cppcheck.log").read_text()
                self.assertIn("sample.c", log)
                self.assertNotIn("cppcheck: error:", log)

    def test_vendor_default_exclusion_and_explicit_inclusion(self):
        source = self.root / "src/vendor/sample.c"
        source.parent.mkdir()
        source.write_text("/* Vendor fixture */\n")
        self.init_repository()
        for include in ("0", "1"):
            with self.subTest(include=include):
                self.calls.unlink(missing_ok=True)
                result = self.run_driver(DRIVER, source,
                                          env=dict(self.env, INCLUDE_VENDOR=include))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.calls.exists(), include == "1")
        result = self.run_driver(DRIVER)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        arguments = json.loads(self.calls.read_text().splitlines()[-1])
        self.assertNotIn(f"--suppress=*:{self.root}/src/vendor/**", arguments)
        self.assertNotIn("--suppress=missingIncludeSystem", arguments)

    def test_full_scan_selects_existing_tracked_module_sources(self):
        tracked = [self.source]
        for name in ("src/compat/sample.c", "src/core/kunit/test.c",
                     "src/core/space [1].c", "src/core/deleted.c",
                     "src/core/generated.mod.c", "userspace/user.c", "test/test.c",
                     "scripts/fixture.c", "src/vendor/vendor.c"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("/* Fixture. */\n")
            if name in ("src/compat/sample.c", "src/core/kunit/test.c",
                        "src/core/space [1].c"):
                tracked.append(path)
        self.init_repository()
        self.git("add", "userspace", "test", "scripts")
        (self.root / "src/core/deleted.c").unlink()
        self.source.with_name("untracked.c").write_text("/* Untracked fixture. */\n")
        result = self.run_driver(DRIVER)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        inputs = [Path(entry["file"]) for entry in self.adapted()]
        self.assertCountEqual(inputs, tracked)

    def test_repeated_runs_do_not_reuse_analyzer_cache_or_remove_existing_files(self):
        old_cache = self.root / ".osa-k/cppcheck_build/user-cache"
        old_cache.parent.mkdir(parents=True)
        old_cache.write_text("preserve existing cache\n")
        self.cppcheck(r"""
import json, os, sys
from pathlib import Path
report = next(arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--checkers-report="))
Path(report).write_text("No critical errors encountered.\nYes  Fixture::check")
cache = Path(next(arg.split("=", 1)[1] for arg in sys.argv
                  if arg.startswith("--cppcheck-build-dir=")))
with open(os.environ["FIXTURE_CALLS"], "a") as calls:
    calls.write(json.dumps(str(cache)) + "\n")
marker = cache / "previous-analysis"
if marker.exists():
    sys.exit(0)
marker.write_text("fixture cached diagnostic")
project = next(arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--project="))
print(f"Checking {json.loads(Path(project).read_text())[0]['file']} ...")
emit("src/core/sample.c:1: error: fixture source finding")
sys.exit(3)
""")
        for _ in range(2):
            result = self.run_driver(DRIVER, self.source)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("1 error: [unclassified]", result.stdout + result.stderr)
            self.assertIn("fixture source finding", self.read_log())
        caches = [Path(json.loads(line)) for line in self.calls.read_text().splitlines()]
        self.assertEqual(len(set(caches)), 2)
        self.assertFalse(any(path.exists() for path in caches))
        self.assertTrue(all(path.is_relative_to(self.root) for path in caches))
        self.assertEqual(old_cache.read_text(), "preserve existing cache\n")

    def test_full_scan_propagates_git_failure(self):
        self.executable(self.bin / "git", "import sys; sys.exit(2)\n")
        result = self.run_driver(DRIVER)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())

    @requires_cppcheck()
    def test_real_full_scan_excludes_untracked_code_and_keeps_working_edits(self):
        self.init_repository()
        untracked = self.source.with_name("untracked.c")
        untracked.write_text("int unrelated(void) { return *(int *)0; }\n")
        env = dict(self.env, PATH=os.environ["PATH"])
        result = self.run_driver(DRIVER, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("untracked.c", self.read_log())
        self.source.write_text("int square(int value) { return *(int *)0; }\n")
        result = self.run_driver(DRIVER, env=env)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(self.read_log(), r"sample.c:1:\d+: error:")
        self.assertIn("[nullPointer]", result.stdout + result.stderr)

    def test_empty_project_is_incomplete_without_starting_analyzer(self):
        self.init_repository()
        self.source.unlink()
        result = self.run_driver(DRIVER)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Empty or invalid compilation database", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_empty_tracked_profile_stops_before_export(self):
        result = self.run_driver(DRIVER, "--profile", "reader")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("No Cppcheck inputs for profile reader", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_excluded_explicit_input_clears_previous_reports(self):
        report_dir = self.root / ".osa-k"
        report_dir.mkdir(parents=True)
        reports = [report_dir / name for name in ("cppcheck.log", "cppcheck_checkers.log")]
        for report in reports:
            report.write_text("old diagnostic\n")
        result = self.run_driver(DRIVER, "userspace/extra/ignored.c")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())
        for report in reports:
            self.assertEqual(report.read_text(), "")

    def test_explicit_selection_keeps_new_module_files_only(self):
        for name in ("userspace/user.c", "src/core/generated.mod.c"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("/* Fixture. */\n")
            for argument in (name, str(path)):
                result = self.run_driver(DRIVER, argument)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(self.calls.exists())
        result = self.run_driver(DRIVER, self.source)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.calls.exists())

    def test_full_scan_preserves_unclassified_information(self):
        self.init_repository()
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        message = "src/core/sample.c:1: information: unknown include context"
        result = self.run_driver(
            DRIVER,
            env=dict(self.env, FIXTURE_DIAGNOSTIC=message),
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("1 information: [unclassified]", result.stdout + result.stderr)
        self.assertIn(message, self.read_log())

    def test_full_scan_reads_the_checker_report(self):
        self.init_repository()
        self.source.write_text("int square(int value) { return value; }\n")
        warning = "sample.c:1: warning: fixture checker report"
        result = self.run_driver(
            DRIVER,
            env=dict(self.env, FIXTURE_REPORT=warning + "\n"),
        )
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(warning, (self.root / ".osa-k/cppcheck_checkers.log").read_text())

    def test_analyzer_failures_reach_full_and_selected_runs(self):
        self.init_repository()
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        for status in (1, 2, 3):
            for script, args in ((DRIVER, ()),
                                 (DRIVER, ("src/core/sample.c",))):
                with self.subTest(status=status, script=script, args=args):
                    result = self.run_driver(
                        script, *args,
                        env=dict(self.env, FIXTURE_STATUS=str(status)),
                    )
                    self.assertEqual(result.returncode, 1 if status == 3 else 2,
                                     result.stdout + result.stderr)
                    self.assertIn("1 error: [unclassified]", result.stdout + result.stderr)
                    self.assertIn("fixture analyzer failure", result.stdout + result.stderr)
                    self.assertIn("Cppcheck:", result.stdout + result.stderr)
                    self.assertNotIn("No issues found", result.stdout + result.stderr)
                    self.assertIn("fixture analyzer failure",
                                  (self.root / ".osa-k/cppcheck.log").read_text())
