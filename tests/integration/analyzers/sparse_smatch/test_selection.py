"""Exercise sparse_smatch selection in an isolated checkout."""

import json
import subprocess
import sys

from osa_k.reporting.invocation import read_invocation
from tests.fixtures.project import KIT

from .fixture import SparseSmatchRunnerCase


class SparseSmatchRunnerSelectionTest(SparseSmatchRunnerCase):
    def test_probe_and_module_use_the_binary_reported_before_changing_directory(self):
        self.executable(self.kernel / "scripts/checker-valid.sh", """
import subprocess, sys
from pathlib import Path
subprocess.run([*sys.argv[1:], '/tmp/explicit-probe.c'], cwd=Path(__file__).parent, check=True)
print('1')
""")
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                local = self.root / "tools" / tool
                self.executable(local, """
import sys
from pathlib import Path
if sys.argv[1:] == ["--version"]:
    print("local checker")
else:
    with Path(__file__).with_suffix(".calls").open("a") as calls:
        print(sys.argv[0], file=calls)
""")
                self.executable(self.bin / tool, "raise SystemExit(7)\n")
                run = self.root / f"report-{tool}"
                result = subprocess.run(
                    [sys.executable, "-B", KIT / "osa-k", "run", tool, "--run-dir", run],
                    cwd=self.root, env=dict(self.env, PATH=f"tools:{self.bin}"),
                    capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                _, reports, _ = read_invocation(run)
                record, sources, _, _ = reports[tool]
                binary = record["tool"]["binary"]
                self.assertEqual(binary, str(local))
                self.assertEqual(local.with_suffix(".calls").read_text().splitlines(), [binary, binary])
                self.assertEqual(sources["completed"], ["src/core/sample.c"])

    def test_only_checked_header_filters_have_a_build_inventory(self):
        for path in ("src/vendor/api.h", "userspace/reader/api.h", "src/core/api.h"):
            header = self.root / path
            header.parent.mkdir(parents=True, exist_ok=True)
            header.touch()
            checked = path == "src/core/api.h"
            for tool in ("sparse", "smatch"):
                with self.subTest(path=path, tool=tool):
                    run = self.root / tool / path
                    result = subprocess.run(
                        [sys.executable, "-B", KIT / "osa-k", "run", tool, path,
                         "--root", self.root, "--run-dir", run],
                        cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    _, reports, _ = read_invocation(run)
                    record, sources, _, _ = reports[tool]
                    self.assertEqual(record["outcome"], "clean" if checked else "skipped")
                    self.assertEqual(sources["basis"], "build" if checked else "unknown")
                    self.assertIsNone(record["coverage"])

    def test_checker_skips_vendor_before_invoking_analyzer(self):
        self.executable(self.bin / "sparse", """
import sys
print("ANALYZER " + repr(sys.argv[1:]))
sys.exit(7)
""")
        for source in ("vendor/sample.c", "./vendor/sample.c", "core/../vendor/sample.c",
                       str(self.root / "src/core/../vendor/sample.c")):
            for include in ("0", "1"):
                with self.subTest(source=source, include=include):
                    result = self.run_checker(
                        "sparse", "-D__KERNEL__", source,
                        env=dict(self.env, INCLUDE_VENDOR=include, FIXTURE_STEPS=json.dumps([source])),
                    )
                    self.assertEqual(result.returncode, 7 if include == "1" else 0)
                    log = max(self.checker_records.glob("*.log"), key=lambda path: path.stat().st_mtime_ns)
                    self.assertEqual("ANALYZER" in log.read_text(), include == "1")
        result = self.run_checker("sparse", "core/vendor-other.c")
        self.assertEqual(result.returncode, 7)

    def test_checker_preserves_native_verbose_argument(self):
        self.executable(self.bin / "sparse", "import sys\nprint(repr(sys.argv[1:]))\n")
        result = self.run_checker("sparse", "--verbose", "core/sample.c")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log, = self.checker_records.glob("*.log")
        self.assertEqual(log.read_text().strip(), "['--verbose', '-fmax-warnings=unlimited', 'core/sample.c']")

    def test_checker_skips_generated_sources_even_with_vendor_enabled(self):
        for tool in ("sparse", "smatch"):
            self.executable(self.bin / tool, "import sys\nprint('ANALYZER')\nsys.exit(7)\n")
            for source in ("sample.mod.c", str(self.root / "src/sample.mod.c")):
                result = self.run_checker(tool, "-D__KERNEL__", source,
                                          env=dict(self.env, INCLUDE_VENDOR="1"))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("ANALYZER", result.stdout)
                log = max(self.checker_records.glob("check-*.json"), key=lambda path: path.stat().st_mtime_ns)
                self.assertEqual(json.loads(log.read_text())["reason"], "Generated module metadata.")

    def test_vendor_selection_override_and_directory_boundaries(self):
        for source in ("vendor/sample.c", "core/vendor-other.c"):
            path = self.root / "src" / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("/* selection fixture */\n")
            for include in ("0", "1"):
                with self.subTest(source=source, include=include):
                    self.calls.unlink(missing_ok=True)
                    result = self.run_driver(
                        "sparse", "src/" + source,
                        env=dict(self.env, INCLUDE_VENDOR=include, FIXTURE_STEPS=json.dumps([source])),
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(self.calls.exists(),
                                     include == "1" or source.startswith("core/"))

    def test_explicit_paths_cannot_escape_module_scope(self):
        outside = self.root / "userspace/reader/main.c"
        outside.write_text("int main(void);\n")
        alias = self.source.with_name("alias.c")
        alias.symlink_to(outside)
        for tool in ("sparse", "smatch"):
            for target in (str(outside), "src/../userspace/reader/main.c", "src/core/alias.c"):
                with self.subTest(tool=tool, target=target):
                    result = self.run_driver(tool, target)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertFalse(self.calls.exists())
            result = self.run_driver(tool, str(self.source))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(self.calls.exists())
            self.calls.unlink()

    def test_success_preserves_sources_index_backup_and_build_artifacts(self):
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                self.calls.unlink(missing_ok=True)
                result = self.run_driver(tool, "src/core/sample.c")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assert_preserved()
                calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
                self.assertEqual(len(calls), 1)
                self.assertIn("build", calls[0])
                self.assertIn("build", calls[0])
                self.assertIn("C=2", calls[0])
                self.assertIn("--no-silent", calls[0])
                self.assertIn("V=0", calls[0])
                self.assert_checker(tool, calls[0])
                self.assertIn("Source findings: 0", result.stdout)

    def test_dispatchers_run_from_another_directory(self):
        diagnostic = "core/sample.c:1: error: fixture diagnostic"
        self.source.write_text(self.source.read_text() + "/* Changed fixture. */\n")
        self.contents[self.source] = self.source.read_bytes()
        for tool in ("sparse", "smatch"):
            for status in (0, 2):
                with self.subTest(tool=tool, status=status):
                    self.calls.unlink(missing_ok=True)
                    result = self.run_driver(
                        tool, "src/core/sample.c", cwd=self.root.parent,
                        env=dict(self.env, FIXTURE_MAKE_STATUS=str(status),
                                 FIXTURE_DIAGNOSTIC=diagnostic),
                    )
                    self.assertEqual(result.returncode, status or 2,
                                     result.stdout + result.stderr)
                    calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
                    self.assertEqual(len(calls), 1)
                    self.assert_checker(tool, calls[0])
                    self.assertIn("fixture diagnostic", result.stdout + result.stderr)
                    self.assert_preserved()

    def test_make_failure_is_reported_and_preserves_files(self):
        result = self.run_driver("sparse", "src/core/sample.c",
                                  env=dict(self.env, FIXTURE_MAKE_STATUS="2",
                                           FIXTURE_STDOUT="analyzer stdout failure",
                                           FIXTURE_DIAGNOSTIC="warning: fixture diagnostic"))
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("fixture diagnostic", result.stdout + result.stderr)
        self.assertIn("analyzer stdout failure",
                      (self.root / ".osa-k/sparse.log").read_text())
        self.assert_preserved()

    def test_status_and_log_reflect_checker_execution(self):
        diagnostic = "core/sample.c:1: warning: fixture diagnostic"
        for tool in ("sparse", "smatch"):
            for status, skip in ((0, ""), (2, ""), (0, "unavailable")):
                with self.subTest(tool=tool, status=status, skip=skip):
                    result = self.run_driver(
                        tool, "src/core/sample.c",
                        env=dict(self.env,
                                 FIXTURE_DIAGNOSTIC=diagnostic,
                                 FIXTURE_MAKE_STATUS=str(status),
                                 FIXTURE_SKIP_CHECK=skip),
                    )
                    self.assertEqual(result.returncode, 2 if status or skip else 1,
                                     result.stdout + result.stderr)
                    log = self.root / f".osa-k/{tool}.log"
                    self.assertEqual(diagnostic in log.read_text(), not skip)

    def test_stdout_and_stderr_diagnostics_are_reported_and_logged(self):
        other = self.root / "src/core/other.c"
        other.write_text("/* Another tracked source for full-file selection. */\n")
        self.commit_source("additional source")
        self.source.write_text(self.source.read_text() + "/* Changed fixture. */\n")
        diagnostic = "core/sample.c:1 sample() error: potential null dereference"
        output = "  CHECK   core/sample.c\n" + diagnostic
        for tool in ("sparse", "smatch"):
            for args in ((), ("src/core/sample.c",)):
                with self.subTest(tool=tool, args=args):
                    result = self.run_driver(
                        tool, *args,
                        env=dict(self.env, FIXTURE_STDOUT=output,
                                 FIXTURE_DIAGNOSTIC="warning: fixture diagnostic"),
                    )
                    self.assertEqual(result.returncode, 1 if tool == "smatch" else 2,
                                     result.stdout + result.stderr)
                    log = (self.root / f".osa-k/{tool}.log").read_text()
                    for message in (diagnostic, "fixture diagnostic"):
                        self.assertIn(message, result.stdout)
                        self.assertIn(message, log)
                    self.assertNotIn("No issues found", result.stdout)
                    self.assertNotIn("CHECK", result.stdout)

    def test_missing_tool_does_not_run_make_or_modify_files(self):
        (self.bin / "sparse").unlink()
        result = self.run_driver("sparse", "src/core/sample.c")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())
        self.assert_preserved()

    def test_equivalent_paths_agree_on_skips_coverage_and_header_diagnostics(self):
        vendor = self.root / "src/vendor"
        vendor.mkdir()
        (vendor / "import.c").touch()
        (self.root / "src/alias").symlink_to(vendor)
        steps = ["core/../vendor/import.c", "alias/import.c", "vendor/../core/sample.c"]
        output = ("src/core/sample.c: note: in included file:\n"
                  "core/../vendor/api.h:1: warning: excluded header\n"
                  "vendor/../core/api.h:2: warning: public header")
        for tool in ("sparse", "smatch"):
            result = self.run_driver(tool, env=dict(self.env, FIXTURE_STEPS=json.dumps(steps),
                                                    FIXTURE_STDOUT=output))
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertNotIn("excluded header", result.stdout)
            self.assertIn("public header", result.stdout)
            summary = json.loads((self.root / f".osa-k/{tool}.json").read_text())
            self.assertEqual(summary["check_steps"], 1)
            self.assertEqual(summary["coverage"]["skipped"], {"policy exclusion": 2})
            self.assertEqual(summary["findings"], 1)
