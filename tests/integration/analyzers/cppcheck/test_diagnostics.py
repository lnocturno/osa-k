"""Exercise cppcheck diagnostics in an isolated checkout."""

from compression import zstd
import json
import os
from pathlib import Path

from tests.requirements import requires_cppcheck
from .fixture import DRIVER, CppcheckCase


class CppcheckDiagnosticsTest(CppcheckCase):
    def test_source_paths_reach_cppcheck(self):
        for argument in ("./src/core/sample.c", "src/core/sample.c", str(self.source)):
            with self.subTest(argument=argument):
                result = self.run_driver(DRIVER, argument)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.adapted()[0]["file"], str(self.source))
                self.assertNotIn("source file does not exist", result.stdout + result.stderr)

    def test_report_paths_and_verbose_commands(self):
        for option in ((), ("--verbose",)):
            result = self.run_driver(DRIVER, self.source, *option)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue((self.root / ".osa-k/cppcheck_checkers.log").is_file())
            self.assertEqual("  $ " in result.stderr, bool(option))
            self.assertNotIn("  $ ", (self.root / ".osa-k/cppcheck.log").read_text())
            arguments = json.loads(self.calls.read_text().splitlines()[-1])
            self.assertIn("--xml", arguments)
            self.assertIn("--xml-version=2", arguments)

    def test_native_exceptions_are_inventoried_without_filtering_emitted_diagnostics(self):
        self.init_repository()
        self.source.write_text("\n"
                               "/* cppcheck-suppress constParameterPointer symbolName=arg ; Retain the callback parameter type. */\n"
                               "void callback(char *arg) { (void)arg; }\n")
        diagnostic = (f"{self.source}:3: style: emitted diagnostic "
                      "[constParameterPointer]")
        for script, args in ((DRIVER, ()), (DRIVER, (self.source,))):
            result = self.run_driver(script, *args,
                                      env=dict(self.env, FIXTURE_DIAGNOSTIC=diagnostic))
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            arguments = json.loads(self.calls.read_text().splitlines()[-1])
            self.assertIn("--inline-suppr", arguments)
            self.assertIn(diagnostic, self.read_log())
            report = json.loads((self.root / ".osa-k/cppcheck.json").read_text())
            self.assertEqual(report["findings"], 1)
            self.assertEqual(report["inline_exceptions"][0]["symbol"], "arg")
            inventory = (self.root / ".osa-k/cppcheck.exceptions.log").read_text()
            self.assertIn("Retain the callback parameter type.", inventory)
            self.assertIn("1 declarations, not suppression hits", result.stdout)

    def test_invalid_exception_blocks_the_checker_and_keeps_an_incomplete_report(self):
        for rule in ("syntaxError", "*"):
            self.source.write_text("/* Invalid exclusion. */\n"
                                   f"/* cppcheck-suppress {rule} ; Invalid exclusion. */\nint value;\n")
            result = self.run_driver(DRIVER, self.source)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertFalse(self.calls.exists())
            report = json.loads((self.root / ".osa-k/cppcheck.json").read_text())
            self.assertEqual(report["outcome"], "incomplete")
            self.assertIn("Invalid inline exception inventory", report["failures"][0])

    def test_coverage_comments_cannot_suppress_incomplete_analysis(self):
        for rule in ("missingIncludeSystem", "missingInclude", "toomanyconfigs"):
            self.source.write_text(f"/* cppcheck-suppress {rule} ; Unreviewed. */\nint value;\n")
            result = self.run_driver(DRIVER, self.source)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertFalse(self.calls.exists())

    def test_syntax_error_suppression_is_rejected_before_analysis(self):
        self.source.write_text(
            "/* cppcheck-suppress syntaxError ; Parser errors must remain visible. */\n"
            "int value;\n")
        result = self.run_driver(DRIVER, self.source)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())
        report = json.loads((self.root / ".osa-k/cppcheck.json").read_text())
        self.assertEqual(report["outcome"], "incomplete")
        self.assertIn("cannot suppress analysis integrity diagnostic syntaxError",
                      report["failures"][0])

    @requires_cppcheck()
    def test_missing_header_requires_an_exact_reviewed_include_site(self):
        header = "fixture_unavailable_kernel_header.h"
        self.source.write_text(f"#include <{header}>\nint value;\n")
        env = dict(self.env, PATH=os.environ["PATH"])
        result = self.run_driver(DRIVER, self.source, env=env)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        path = self.isolated_settings() / "cppcheck/config.json"
        policy = json.loads(path.read_text())
        group = policy["omitted_system_headers"][0]
        group["headers"].append(header)
        group["profiles"] = ["reader"]
        path.write_text(json.dumps(policy))
        result = self.run_driver(DRIVER, self.source, env=env)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        group["profiles"] = ["module"]
        path.write_text(json.dumps(policy))
        result = self.run_driver(DRIVER, self.source, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @requires_cppcheck()
    def test_native_suppression_binds_only_the_named_symbol_and_statement(self):
        env = dict(self.env, PATH=os.environ["PATH"])
        for symbol, suppressed in (("drives", True), ("other", False)):
            self.source.write_text(
                "int main(void) {\n"
                "\n"
                "/* cppcheck-suppress unassignedVariable ; The fixture deliberately leaves the value uninitialized. */\n"
                f"int {symbol};\n"
                "\n"
                "/* cppcheck-suppress uninitvar symbolName=drives ; Exercise the native symbol filter. */\n"
                f"return {symbol};\n}}\n")
            result = self.run_driver(DRIVER, self.source, env=env)
            self.assertEqual(result.returncode == 0, suppressed, result.stdout + result.stderr)
            self.assertEqual("[uninitvar]" in self.read_log(), not suppressed)
        self.source.write_text(
            "int main(void) {\nint drives;\n"
            "\n"
            "/* cppcheck-suppress uninitvar symbolName=drives ; This annotation must not affect the later return. */\n"
            "int initialized = 0;\nreturn drives + initialized;\n}\n")
        result = self.run_driver(DRIVER, self.source, env=env)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[uninitvar]", self.read_log())

    def test_summary_groups_findings_and_shows_native_findings_without_progress(self):
        self.init_repository()
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        self.cppcheck("""
import os, sys
from pathlib import Path
report = next(arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--checkers-report="))
Path(report).write_text("No critical errors encountered.\\nYes  Fixture::check")
sys.stdout.write(os.environ['FIXTURE_OUTPUT'])
sys.stdout.flush()
emit(os.environ["FIXTURE_DIAGNOSTIC"])
sys.exit(int(os.environ['FIXTURE_STATUS']))
""")
        progress = "Checking src/core/sample.c: WARNING=1...\n1/1 files checked 100% done\n"
        diagnostics = (
            "src/core/sample.c:1: error: first error [nullPointer]\n"
            "src/core/sample.c:2: note: context containing warning: or error:\n"
            "/tmp/checkout [x]/other.c:3:7: error: another pointer [nullPointer]\n"
            "src/core/sample.c:4: warning: warning text [uninitvar]\n"
            "src/core/sample.c:5: warning: no diagnostic identifier [unclassified]\n"
            "src/core/sample.c:6: style: a callback [constParameterCallback]\n"
            "src/core/sample.c:7: performance: a copy [passedByValue]\n"
            "src/core/sample.c:8: portability: a cast [invalidPointerCast]\n"
            "nofile:0: information: Active checkers: 1/2 [checkersReport]\n"
        )
        expected = (
            "2 errors / 2 warnings / 1 portability / 1 performance / 1 style / 0 information.",
            "2 error: [nullPointer]", "1 warning: [unclassified]", "1 warning: [uninitvar]",
            "1 style: [constParameterCallback]", "1 performance: [passedByValue]",
            "1 portability: [invalidPointerCast]", "Tool coverage: 1 checkersReport messages",
        )
        for script, args in ((DRIVER, ()), (DRIVER, (self.source,))):
            for status in (0, 1, 2, 3):
                with self.subTest(script=script, args=args, status=status):
                    result = self.run_driver(
                        script, *args, env=dict(self.env, FIXTURE_OUTPUT=progress,
                                               FIXTURE_DIAGNOSTIC=diagnostics,
                                               FIXTURE_STATUS=str(status)))
                    self.assertEqual(result.returncode, 1 if status in (0, 3) else 2,
                                     result.stdout + result.stderr)
                    for summary in expected:
                        self.assertIn(summary, result.stdout + result.stderr)
                    self.assertLess(result.stdout.index("error: [nullPointer]"),
                                    result.stdout.index("warning: [uninitvar]"))
                    self.assertLess(result.stdout.index("warning: [uninitvar]"),
                                    result.stdout.index("style: [constParameterCallback]"))
                    self.assertIn("Active checkers: 1/2", result.stdout)
                    self.assertIn("src/core/sample.c:4: warning: warning text [uninitvar]",
                                  result.stdout)
                    self.assertIn("src/core/sample.c:2: note: context", result.stdout)
                    self.assertIn("Checking src/core/sample.c ...", self.read_log())
                    self.assertIn(diagnostics, self.read_log())
                    manifest = json.loads(
                        (self.root / ".osa-k/cppcheck.json").read_text())
                    raw = Path(manifest["profiles"][0]["directory"]) / "progress.log.zst"
                    self.assertEqual(zstd.decompress(raw.read_bytes()).decode(), progress)
                    for detail in ("first error", "context containing",
                                   "a callback", "[x]/other.c"):
                        self.assertIn(detail, result.stdout + result.stderr)
                    for detail in ("Checking src", "1/1 files checked"):
                        self.assertNotIn(detail, result.stdout + result.stderr)

    def test_failure_without_recognized_diagnostics_is_not_reported_as_clean(self):
        self.cppcheck("""
import sys
print('cppcheck: error: Could not load library configuration.', file=sys.stderr)
sys.exit(7)
""")
        result = self.run_driver(DRIVER, self.source)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Cppcheck: INCOMPLETE", result.stdout + result.stderr)
        self.assertIn("exit 7", result.stdout + result.stderr)
        self.assertNotIn("No issues found", result.stdout + result.stderr)
        self.assertIn("Could not load library configuration", self.read_log())

    def test_incomplete_analysis_fails_even_when_analyzer_returns_success(self):
        for diagnostic in ("noValidConfiguration", "internalAstError", "syntaxError",
                           "unknownMacro", "preprocessorErrorDirective", "internalError",
                           "cppcheckError", "directiveAsMacroParameter"):
            with self.subTest(diagnostic=diagnostic):
                result = self.run_driver(
                    DRIVER, self.source,
                    env=dict(self.env, FIXTURE_DIAGNOSTIC=
                             f"{self.source}:1: information: incomplete [{diagnostic}]"),
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("INCOMPLETE [module, batch 1]:", result.stdout + result.stderr)

    def test_critical_or_empty_coverage_cannot_report_success(self):
        self.init_repository()
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        for coverage in ("", " \n", "Critical errors\nThere were critical errors.\n"):
            for script, args in ((DRIVER, ()), (DRIVER, (self.source,))):
                with self.subTest(coverage=coverage, script=script, args=args):
                    result = self.run_driver(
                        script, *args, env=dict(self.env, FIXTURE_REPORT=coverage))
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("INCOMPLETE [module, batch 1]:", result.stdout + result.stderr)
                    self.assertNotIn("No issues found", result.stdout + result.stderr)
                    report = self.root / ".osa-k/cppcheck_checkers.log"
                    self.assertTrue(report.read_text().endswith(coverage))

    def test_missing_coverage_is_not_replaced_by_a_previous_report(self):
        result = self.run_driver(DRIVER, self.source)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.cppcheck("pass\n")
        result = self.run_driver(DRIVER, self.source)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("INCOMPLETE [module, batch 1]:", result.stdout + result.stderr)
        report = self.root / ".osa-k/cppcheck_checkers.log"
        self.assertEqual(report.read_bytes(), b"")
