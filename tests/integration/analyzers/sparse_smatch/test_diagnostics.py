"""Exercise sparse_smatch diagnostics in an isolated checkout."""

import json
import shlex
from pathlib import Path

from .fixture import SparseSmatchRunnerCase


class SparseSmatchRunnerDiagnosticsTest(SparseSmatchRunnerCase):
    def test_missing_smatch_data_fails_before_make(self):
        result = self.run_driver(
            "smatch",
            env=dict(self.env, SMATCH_DATA_DIR=str(self.root / "missing")),
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SMATCH_DATA_DIR", result.stdout)
        self.assertFalse(self.calls.exists())
        self.assert_preserved()

    def test_invalid_kernel_tree_stops_before_make(self):
        for tool in ("sparse", "smatch"):
            for value in (None, "", "kernel", str(self.root / "missing")):
                with self.subTest(tool=tool, kernel=value):
                    env = self.env.copy()
                    if value is None:
                        del env["KERNEL_BUILD"]
                    else:
                        env["KERNEL_BUILD"] = value
                    result = self.run_driver(tool, env=env)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("KERNEL_BUILD", result.stdout)
                    self.assertFalse(self.calls.exists())

    def test_kernel_checker_probe_rejects_before_module_build(self):
        probe = self.kernel / "scripts/checker-valid.sh"
        for status, output in ((0, "0"), (2, "1"), (0, "")):
            self.executable(probe, f"import sys\nprint({output!r})\nsys.exit({status})\n")
            for tool in ("sparse", "smatch"):
                result = self.run_driver(tool, "src/core/sample.c")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("Module build was not started", result.stdout)
                self.assertFalse(self.calls.exists())
                log = self.root / f".osa-k/{tool}.build.log"
                self.assertIn("Checker rejected", log.read_text())
                self.assert_preserved()

    def test_kernel_checker_probe_receives_wrapped_tool_and_flags(self):
        self.executable(self.kernel / "scripts/checker-valid.sh", """
import json, os, sys
from pathlib import Path
Path(os.environ['FIXTURE_CALLS'] + '.probe').write_text(json.dumps(sys.argv[1:]))
import subprocess
subprocess.run([*sys.argv[1:], '/tmp/checker-probe.c'], check=True)
print('1')
""")
        for tool in ("sparse", "smatch"):
            result = self.run_driver(tool, "src/core/sample.c",
                                      env=dict(self.env, CHECKFLAGS="-DPROBE=1"))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            probe_args = json.loads(Path(str(self.calls) + ".probe").read_text())
            make_args = json.loads(self.calls.read_text().splitlines()[-1])
            checker = shlex.split(next(arg.removeprefix("CHECK=") for arg in make_args
                                       if arg.startswith("CHECK=")))
            self.assertEqual(probe_args[:5], checker[:5])
            self.assertEqual(probe_args[6:], [*checker[6:], "-DPROBE=1"])
            probe = json.loads(Path(probe_args[5]).read_text())
            self.assertTrue(probe["probe"])
            self.assertEqual(probe["analyzer"], tool)
            self.assertEqual(Path(probe["records"]), Path(checker[5]).parent.parent / "probe")

    def test_errors_fail_even_when_make_succeeds(self):
        for message in ("core/sample.c:1: error: Expected token",
                        "core/sample.c:1:2: error: undefined identifier",
                        "include/a:b.h:1:2: error: undefined identifier",
                        "include/a:12:b.h:1:2: error: undefined identifier",
                        "warning.c:1:2: error: undefined identifier",
                        "warning[1].h:1:2: error: undefined identifier",
                        "core/sample.c:1 sample() error: invalid pointer"):
            for tool in ("sparse", "smatch"):
                with self.subTest(tool=tool, message=message):
                    result = self.run_driver(
                        tool, "src/core/sample.c",
                        env=dict(self.env, FIXTURE_DIAGNOSTIC=message),
                    )
                    expected = 1 if tool == "smatch" and "sample()" in message else 2
                    self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                    self.assertIn(f"Translation units completed: {int(expected == 1)}/1", result.stdout)
                    self.assertIn("Source findings: 1" if expected == 1 else "frontend errors: 1",
                                  result.stdout)
                    self.assertIn(message,
                                  (self.root / f".osa-k/{tool}.log").read_text())

    def test_warnings_fail_even_when_make_succeeds(self):
        messages = ("core/sample.c:1: warning: fixture diagnostic",
                    "core/sample.c:1:2: warning: fixture diagnostic",
                    "core/sample.c:1 sample() warn: fixture diagnostic",
                    "warning: fixture diagnostic",
                    "warning[coverage]: see core/other.c:1:2: error: invalid pointer",
                    "warning: see core/sample.c:1:2",
                    "warning: quoted core/other.c:1:2: error: invalid pointer",
                    "smatch: WARNING [coverage]: see core/other.c:1:2",
                    "smatch: WARNING [coverage]: fixture diagnostic",
                    "make[2]: warning: jobserver unavailable")
        for tool in ("sparse", "smatch"):
            for message in messages:
                with self.subTest(tool=tool, message=message):
                    result = self.run_driver(
                        tool, "src/core/sample.c",
                        env=dict(self.env, FIXTURE_DIAGNOSTIC=message),
                    )
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("Source findings: 1", result.stdout)
                    self.assertIn("Translation units completed: 1/1", result.stdout)
                    self.assertIn(message, result.stdout)
                    self.assertIn(message,
                                  (self.root / f".osa-k/{tool}.log").read_text())
                    self.assert_preserved()

    def test_unselected_warnings_and_errors_keep_different_status_contracts(self):
        other = self.source.with_name("other.c")
        other.write_text("int other;\n")
        self.commit_source("additional source")
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        for tool in ("sparse", "smatch"):
            for severity in ("warning", "error"):
                message = f"core/other.c:1: {severity}: fixture diagnostic"
                for args in ((), ("src/core/sample.c",)):
                    with self.subTest(tool=tool, severity=severity, args=args):
                        result = self.run_driver(
                            tool, *args,
                            env=dict(self.env, FIXTURE_DIAGNOSTIC=message),
                        )
                        expected = 2 if severity == "error" else int(not args)
                        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                        self.assertEqual(message in result.stdout, severity == "error" or not args)
                        self.assertIn(message,
                                      (self.root / f".osa-k/{tool}.log").read_text())

    def test_build_environment_warning_is_retained_without_claiming_a_source_finding(self):
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                result = self.run_driver(
                    tool, "src/core/sample.c",
                    env=dict(self.env, FIXTURE_BUILD_OUTPUT=self.pahole_warning),
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                summary = (self.root / f".osa-k/{tool}.summary.log").read_text()
                self.assertIn("Build/environment messages", summary)
                self.assertIn("Source findings: 0", summary)
                self.assertIn(self.pahole_warning, summary)
                self.assertIn(summary, result.stdout)
                log = self.root / f".osa-k/{tool}.build.log"
                self.assertIn(self.pahole_warning, log.read_text())
                self.assertNotIn("pahole", (log.with_name(tool + ".log")).read_text())
                self.assert_preserved()

    def test_build_messages_and_checker_messages_have_independent_status(self):
        for tool in ("sparse", "smatch"):
            for message in (self.pahole_warning, "warning: new environment message",
                            "make[2]: warning: jobserver unavailable"):
                for origin in ("BUILD_OUTPUT", "DIAGNOSTIC"):
                    with self.subTest(tool=tool, message=message, origin=origin):
                        result = self.run_driver(
                            tool,
                            env=dict(self.env, **{"FIXTURE_" + origin: message}),
                        )
                        self.assertEqual(result.returncode, int(origin == "DIAGNOSTIC"),
                                         result.stdout + result.stderr)
                        self.assertIn(message, result.stdout + result.stderr)
            result = self.run_driver(
                tool, env=dict(self.env, FIXTURE_MAKE_STATUS="2",
                FIXTURE_BUILD_OUTPUT=self.pahole_warning + "\nBTF: pahole failed"))
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("Kbuild: FAIL (exit 2)", result.stdout)

    def test_included_header_warning_alone_fails_selected_analysis(self):
        for tool in ("sparse", "smatch"):
            for context in ("core/sample.c: note: in included file:",
                            "In file included from core/sample.c:1:"):
                output = context + "\ninclude/deep:detail.h:1: warning: included diagnostic\n"
                with self.subTest(tool=tool, context=context):
                    result = self.run_driver(
                        tool, "src/core/sample.c",
                        env=dict(self.env, FIXTURE_STDOUT=output),
                    )
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("Source findings: 1", result.stdout)
                    self.assertIn("included diagnostic", result.stdout)

    def test_vendor_header_warning_status_follows_scope_opt_in(self):
        output = ("core/sample.c: note: in included file:\n"
                  "vendor/include/vendor.h:1: warning: vendor diagnostic\n")
        for tool in ("sparse", "smatch"):
            for include in ("0", "1"):
                with self.subTest(tool=tool, include=include):
                    result = self.run_driver(
                        tool, "src/core/sample.c",
                        env=dict(self.env, FIXTURE_STDOUT=output, INCLUDE_VENDOR=include),
                    )
                    self.assertEqual(result.returncode, int(include), result.stdout + result.stderr)
                    self.assertEqual("vendor diagnostic" in result.stdout, include == "1")
                    self.assertIn(output, (self.root / f".osa-k/{tool}.log").read_text())

    def test_note_quoting_an_error_does_not_fail(self):
        message = "core/sample.c:1: note: quoted diagnostic says other.c:2: error: token"
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                result = self.run_driver(
                    tool, "src/core/sample.c",
                    env=dict(self.env, FIXTURE_DIAGNOSTIC=message),
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(message, result.stdout)
                self.assertIn("Source findings: 0", result.stdout)

    def test_warnings_block_full_and_selected_runs(self):
        message = "core/sample.c:1: warning: possible null pointer dereference"
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        self.contents[self.source] = self.source.read_bytes()
        for tool in ("sparse", "smatch"):
            for args in ((), ("src/core/sample.c",)):
                with self.subTest(tool=tool, args=args):
                    result = self.run_driver(
                        tool, *args,
                        env=dict(self.env, FIXTURE_DIAGNOSTIC=message),
                    )
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(message, result.stdout)
                    self.assertIn(message,
                                  (self.root / f".osa-k/{tool}.log").read_text())
                    self.assert_preserved()
