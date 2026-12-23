"""Exercise checkpatch accounting behavior in temporary sample repositories."""

import os
import signal
import subprocess
import sys
import time

from tests.fixtures.checkpatch import diagnostic, stub
from tests.requirements import requires_checkpatch
from tests.fixtures.driver import DriverTest
from tests.fixtures.project import KIT


class CheckpatchAccountingTest(DriverTest):

    def setUp(self):
        super().setUp()
        self.init_repository()
        self.base = self.git("rev-parse", "HEAD")
        self.marker = ("/* checkpatch-suppress-macro COMPLEX_MACRO ; "
                       "Initializer entries for the fixture. */\n")
        self.source.write_text("\n" * 1447 + self.marker +
                               "#define FIXTURE_INITIALIZER value, other\n")
        self.commit_source("change fixture")

    def selections(self):
        return ((self.source,), (), ("--base", self.base), ("--commits", self.base))

    def remove_marker(self):
        self.source.write_text(self.source.read_text().replace(self.marker, "/* Fixture. */\n"))
        self.git("add", "src")
        self.git("commit", "--amend", "--no-edit", "-q")

    def diagnostic(self, *, path="src/core/sample.c", name="FIXTURE_INITIALIZER",
                   kind="COMPLEX_MACRO"):
        return (f"ERROR:{kind}: fixture diagnostic\n#12: FILE: {path}:1449:\n"
                f"+#define {name} value, other\n\n")

    def checker(self, report, *, status=1, stderr=""):
        diagnostics = [diagnostic(block) for block in report.split("\n\n")
                       if block.startswith("ERROR:") and block.count(":") >= 2]
        totals = False
        for line in report.splitlines():
            if line.startswith("total: "):
                totals = dict(errors=int(line.split()[1]), warnings=0, checks=0)
        stub(self.bin, f"sys.stdout.write({report!r})\nemit({diagnostics!r}, totals={totals!r})\n"
             f"sys.stderr.write({stderr!r})\nsys.exit({status})\n")

    def totals(self, errors):
        return f"total: {errors} errors, 0 warnings, 0 checks, 100 lines checked\nsrc/core/sample.c has no obvious style problems and is ready for submission.\n"

    def test_only_native_events_can_drive_the_verdict(self):
        stub(self.bin, f"print({self.diagnostic() + self.totals(1)!r})\nemit()")
        result = self.run_driver("checkpatch")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("EXEMPT:", (self.root / ".osa-k/checkpatch.effective.out").read_text())
        stub(self.bin, f"print({self.totals(0)!r})")
        result = self.run_driver("checkpatch")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Incomplete Checkpatch output", result.stderr)

    def test_empty_policy_preserves_all_diagnostics_and_failure_status(self):
        self.remove_marker()
        report = self.diagnostic() + self.totals(1)
        self.checker(report)
        for args in self.selections():
            with self.subTest(args=args):
                result = self.run_driver("checkpatch", *args)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                raw = self.root / ".osa-k/checkpatch.out"
                effective = raw.with_name("checkpatch.effective.out")
                self.assertEqual(raw.read_text(), report)
                self.assertIn(self.diagnostic(), effective.read_text())
                self.assertIn("total (before exemptions): 1 errors", effective.read_text())
                self.assertIn("total (after policy): 1 errors", effective.read_text())
                self.assertNotIn("EXEMPT:", effective.read_text())
                self.assertNotIn("approved COMPLEX_MACRO exceptions", result.stderr)

    def test_all_modes_accept_only_approved_diagnostics_and_preserve_raw_output(self):
        report = self.diagnostic() + self.totals(1)
        self.checker(report)
        for args in self.selections():
            with self.subTest(args=args):
                result = self.run_driver("checkpatch", *args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("1 approved COMPLEX_MACRO exceptions", result.stderr)
                raw = self.root / ".osa-k/checkpatch.out"
                effective = raw.with_name("checkpatch.effective.out").read_text()
                self.assertEqual(raw.read_text(), report)
                self.assertIn("EXEMPT:COMPLEX_MACRO:", effective)
                self.assertNotIn("ERROR:COMPLEX_MACRO:", effective)
                self.assertIn("total (before exemptions): 1 errors", effective)
                self.assertIn("0 active errors / 0 warnings / 0 checks", result.stdout)
                self.assertIn("Non-blocking diagnostics: 1", result.stdout)
                self.assertIn("Native diagnostics before local exceptions: 1 errors", result.stdout)
                self.assertNotIn("EXEMPT:COMPLEX_MACRO:", result.stdout)
                self.assertNotIn("ERROR:COMPLEX_MACRO:", result.stdout)

    def test_unapproved_names_paths_and_other_types_still_fail(self):
        for extra in (self.diagnostic(name="FIXTURE_NEW_INITIALIZER"),
                      self.diagnostic(name="FIXTURE_INITIALIZER_EXTRA"),
                      self.diagnostic(path="src/core/other.c"),
                      self.diagnostic(path="/outside/src/core/sample.c"),
                      self.diagnostic(kind="ASSIGN_IN_IF")):
            with self.subTest(extra=extra):
                report = self.diagnostic() + extra + self.totals(2)
                self.checker(report)
                result = self.run_driver("checkpatch")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("1 active errors / 0 warnings / 0 checks", result.stdout)
                effective = self.root / ".osa-k/checkpatch.effective.out"
                self.assertIn(extra, effective.read_text())

    def test_absolute_path_inside_repository_is_recognized(self):
        report = self.diagnostic(path=self.root / "src/core/sample.c") + self.totals(1)
        self.checker(report)
        result = self.run_driver("checkpatch", self.source)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("EXEMPT:COMPLEX_MACRO:",
                      (self.root / ".osa-k/checkpatch.effective.out").read_text())

    def test_relative_file_from_subdirectory_uses_the_same_source(self):
        report = self.diagnostic(path=str(self.source.relative_to(self.root))) + self.totals(1)
        self.checker(report)
        result = self.run_driver("checkpatch", str(self.source.relative_to(self.root)), cwd=self.source.parent)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("EXEMPT:COMPLEX_MACRO:",
                      (self.root / ".osa-k/checkpatch.effective.out").read_text())

    def test_continuation_is_exempt_but_the_next_macro_is_not(self):
        self.source.write_text("\n" * 1447 + self.marker +
                               "#define FIXTURE_INITIALIZER \\\n\tvalue, other\n"
                               "#define NEXT value, other\n")
        continuation = self.diagnostic().replace(":1449:", ":1450:").replace(
            "+#define FIXTURE_INITIALIZER value, other", "+\tvalue, other")
        next_macro = self.diagnostic(name="NEXT").replace(":1449:", ":1451:")
        self.checker(continuation + next_macro + self.totals(2))
        result = self.run_driver("checkpatch")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("1 approved COMPLEX_MACRO exceptions", result.stderr)
        self.assertIn(next_macro, (self.root / ".osa-k/checkpatch.out").read_text())

    def test_invalid_comment_fails_even_without_native_findings(self):
        self.source.write_text(self.marker.replace("COMPLEX_MACRO", "spacing") +
                               "#define FIXTURE_INITIALIZER value, other\n")
        self.checker(self.totals(0), status=0)
        result = self.run_driver("checkpatch")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("expected a standalone", result.stderr)
        self.assertEqual((self.root / ".osa-k/checkpatch.out").read_text(),
                         self.totals(0))

    def test_commit_does_not_borrow_later_exception(self):
        self.remove_marker()
        self.source.write_text(self.source.read_text().replace("/* Fixture. */\n", self.marker))
        self.commit_source("approve macro")
        self.checker(self.diagnostic() + self.totals(1))
        result = self.run_driver("checkpatch", "--commits", self.base)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("ERROR:COMPLEX_MACRO:"), 1)
        self.assertNotIn("EXEMPT:COMPLEX_MACRO:", result.stdout)
        effective = (self.root / ".osa-k/checkpatch.effective.out").read_text()
        self.assertEqual(effective.count("EXEMPT:COMPLEX_MACRO:"), 1)

    def test_stdin_patch_does_not_borrow_worktree_exception(self):
        self.checker(self.diagnostic() + self.totals(1))
        patch = ("diff --git a/src/core/sample.c b/src/core/sample.c\n"
                 "--- a/src/core/sample.c\n+++ b/src/core/sample.c\n"
                 "@@ -1448,0 +1449,1 @@\n+#define FIXTURE_INITIALIZER value, other\n")
        result = self.run_driver("checkpatch", "-", input=patch)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("EXEMPT:", result.stdout)
        patch = patch.replace("@@ -1448,0 +1449,1 @@\n",
                              "@@ -1448,0 +1448,2 @@\n+" + self.marker)
        result = self.run_driver("checkpatch", "-", input=patch)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("EXEMPT:COMPLEX_MACRO:",
                      (self.root / ".osa-k/checkpatch.effective.out").read_text())

    def test_interruption_preserves_partial_raw_diagnostics(self):
        stub(self.bin,
                        "import sys, time\nprint('ERROR: partial diagnostic', flush=True)\n"
                        "print('checker stderr', file=sys.stderr, flush=True)\n"
                        "time.sleep(20)\n")
        process = subprocess.Popen(
            self.command("checkpatch"), cwd=self.root,
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        raw = self.root / ".osa-k/checkpatch.out"
        try:
            deadline = time.monotonic() + 5
            while not raw.exists() or "ERROR: partial diagnostic" not in raw.read_text():
                self.assertLess(time.monotonic(), deadline, "raw diagnostics were buffered")
                time.sleep(0.01)
            process.send_signal(signal.SIGTERM)
            stdout, stderr = process.communicate(timeout=5)
            self.assertNotEqual(process.returncode, 0, stdout + stderr)
            self.assertIn("ERROR: partial diagnostic", raw.read_text())
            self.assertIn("checker stderr", raw.read_text())
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

    def test_direct_check_can_finish_while_a_managed_run_owns_its_artifacts(self):
        stub(self.bin, """
import os, sys, time
from pathlib import Path
if '--version' in sys.argv:
    print('Version: fixture')
    sys.exit(0)
root = Path(os.environ['FIXTURE_ROOT'])
label = os.environ['FIXTURE_LABEL']
print(label + ' diagnostics', flush=True)
(root / (label + '-started')).touch()
if label == 'common':
    deadline = time.monotonic() + 10
    while not (root / 'release').exists():
        if time.monotonic() > deadline:
            sys.exit(9)
        time.sleep(0.01)
emit()
""")
        env = dict(self.env, FIXTURE_ROOT=str(self.root), FIXTURE_LABEL="common")
        common = subprocess.Popen(
            [sys.executable, "-B", str(KIT / "osa-k"),
             "run", "checkpatch", "--project", "sample"],
            cwd=self.root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        direct = None
        try:
            deadline = time.monotonic() + 10
            while not (self.root / "common-started").exists():
                self.assertIsNone(common.poll(), "common driver exited early")
                self.assertLess(time.monotonic(), deadline, "common checker did not start")
                time.sleep(0.01)
            direct = subprocess.Popen(
                [*self.command("checkpatch"), str(self.source)],
                cwd=self.root, env=dict(env, FIXTURE_LABEL="direct"),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            out, err = direct.communicate(timeout=10)
            self.assertEqual(direct.returncode, 0, out + err)
            self.assertIsNone(common.poll())
            (self.root / "release").touch()
            out, err = common.communicate(timeout=10)
            self.assertEqual(common.returncode, 0, out + err)
            report, = (self.root / ".osa-k/reports").glob(
                "run-*/reports/checkpatch/artifacts/checkpatch.out")
            self.assertIn("common diagnostics", report.read_text())
            self.assertNotIn("direct diagnostics", report.read_text())
            self.assertIn("direct diagnostics", (self.root / ".osa-k/checkpatch.out")
                          .read_text())
        finally:
            (self.root / "release").touch()
            for process in (common, direct):
                if process is not None:
                    if process.poll() is None:
                        process.send_signal(signal.SIGTERM)
                    process.communicate(timeout=10)

    def test_all_modes_reject_stderr_even_with_native_success_and_no_exceptions(self):
        self.remove_marker()
        failure = "cannot read selected input\n"
        for status in (0, 1, 2, 7):
            self.checker("", status=status, stderr=failure)
            for args in self.selections():
                with self.subTest(status=status, args=args):
                    result = self.run_driver("checkpatch", *args)
                    expected = 1 if "--base" in args or "--commits" in args else status or 2
                    self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                    raw = self.root / ".osa-k/checkpatch.out"
                    effective = raw.with_name("checkpatch.effective.out")
                    self.assertEqual(raw.read_text(), failure)
                    self.assertEqual(effective.read_text(), failure)

    def test_tool_failures_and_incomplete_reports_do_not_become_success(self):
        diagnostic = self.diagnostic()
        for report, status, stderr in (
                (diagnostic + self.totals(1), 2, ""),
                (diagnostic + self.totals(1), 0, "cannot read another input\n"),
                (diagnostic + self.totals(1), 1, "cannot read another input\n"),
                (diagnostic, 1, ""),
                (diagnostic + self.totals(2), 1, ""),
                ("checker failed\n", 1, "")):
            with self.subTest(report=report, status=status, stderr=stderr):
                self.checker(report, status=status, stderr=stderr)
                result = self.run_driver("checkpatch")
                self.assertEqual(result.returncode, status or 2, result.stdout + result.stderr)
                raw = self.root / ".osa-k/checkpatch.out"
                self.assertEqual(raw.read_text(), report + stderr)

    def test_exemption_cannot_clear_a_missing_file_result(self):
        (self.source.parent / "other.c").write_text("int value;\n")
        self.git("add", "src")
        stub(self.bin, f"emit([{diagnostic(self.diagnostic())!r}], inputs=names[:1])\nsys.exit(1)")
        result = self.run_driver("checkpatch")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expected 2 completions, got 1", result.stderr)

    def test_a_failing_commit_is_not_cleared_by_an_exempt_commit(self):
        self.source.write_text(self.source.read_text() + "/* Another fixture. */\n")
        self.commit_source("later fixture")
        report = self.diagnostic() + self.totals(1)
        stub(self.bin,
                        "import sys\npatch = sys.stdin.read()\n"
                        f"if 'later fixture' in patch: emit([{diagnostic(self.diagnostic())!r}])\n"
                        f"sys.stdout.write({report!r} if 'later fixture' in patch "
                        "else 'checker failed\\n')\nsys.exit(1)\n")
        result = self.run_driver("checkpatch", "--commits", self.base)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("EXEMPT:COMPLEX_MACRO:",
                      (self.root / ".osa-k/checkpatch.effective.out").read_text())
        self.assertIn("checker failed",
                      (self.root / ".osa-k/checkpatch.out").read_text())

    def test_macro_text_in_another_record_cannot_supply_an_exception(self):
        report = ("ERROR:COMPLEX_MACRO: fixture diagnostic\n"
                  "#12: FILE: src/core/sample.c:1449:\n+unknown();\n\n"
                  "+#define FIXTURE_INITIALIZER value, other\n\n" + self.totals(1))
        self.checker(report)
        result = self.run_driver("checkpatch", self.source)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual((self.root / ".osa-k/checkpatch.out").read_text(), report)

    @requires_checkpatch("diff")
    def test_real_checkpatch_exception_and_new_macro(self):
        path = self.root / "src/core/sample.c"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.marker + "#define FIXTURE_INITIALIZER FIRST, SECOND\n")
        env = dict(self.env, PATH=os.environ["PATH"])
        result = self.run_driver("checkpatch", path, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("EXEMPT:COMPLEX_MACRO:",
                      (self.root / ".osa-k/checkpatch.effective.out").read_text())
        path.write_text(path.read_text() + "#define FIXTURE_NEW_INITIALIZER FIRST, SECOND\n")
        result = self.run_driver("checkpatch", path, env=env)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[COMPLEX_MACRO]", result.stdout)
        self.assertIn("+#define FIXTURE_NEW_INITIALIZER",
                      (self.root / ".osa-k/checkpatch.out").read_text())

    def test_parent_after_symlink_cannot_select_another_source(self):
        src = self.root / "src"
        (src / "core/build").mkdir()
        (src / "current").symlink_to("core/build")
        (src / "sample.c").write_text("int other;\n")
        result = self.run_driver("checkpatch", "src/current/../sample.c")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("changes its destination", result.stderr)

    def test_tracked_alias_requires_its_own_completion(self):
        alias = self.root / "src/kunit/sample.c"
        alias.parent.mkdir()
        alias.symlink_to("../core/sample.c")
        self.commit_source("add the alias")
        stub(self.bin, "emit(inputs=names[:1] * 2)")
        result = self.run_driver("checkpatch")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Unexpected Checkpatch input", result.stderr)
        self.assertIn("kunit/sample.c", result.stderr)
        stub(self.bin, "emit()")
        result = self.run_driver("checkpatch")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_equal_totals_cannot_cover_a_repeated_completion(self):
        second = self.source.with_name("second.c")
        second.write_text("int second;\n")
        stub(self.bin, "emit(inputs=names[:1] * 2)")
        result = self.run_driver("checkpatch", self.source, second)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Unexpected Checkpatch input", result.stderr)
        self.assertIn("second.c", result.stderr)
