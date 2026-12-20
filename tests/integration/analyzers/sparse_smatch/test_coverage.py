"""Exercise sparse_smatch coverage in an isolated checkout."""

import json
import subprocess
from pathlib import Path

from tests.fixtures.project import KIT
from .fixture import SparseSmatchRunnerCase


class SparseSmatchRunnerCoverageTest(SparseSmatchRunnerCase):
    def test_skipped_checker_fails_even_when_make_succeeds(self):
        self.source.write_text(self.source.read_text() + "/* Changed fixture. */\n")
        self.contents[self.source] = self.source.read_bytes()
        for tool in ("sparse", "smatch"):
            for skipped in ("unavailable", "silent"):
                for args in ((), ("src/core/sample.c",)):
                    with self.subTest(tool=tool, skipped=skipped, args=args):
                        log = self.root / f".osa-k/{tool}.log"
                        log.parent.mkdir(parents=True, exist_ok=True)
                        log.write_text("  CHECK   previous-run.c\n")
                        result = self.run_driver(
                            tool, *args,
                            env=dict(self.env, FIXTURE_SKIP_CHECK=skipped,
                                     FIXTURE_DIAGNOSTIC=""),
                        )
                        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertIn("analysis did not run", result.stdout)
                        self.assertNotIn("No issues found", result.stdout + result.stderr)
                        self.assertNotIn("previous-run.c", log.read_text())
                        self.assert_preserved()

    def test_repeated_build_steps_count_as_distinct_translation_units(self):
        for tool, missing in (("sparse", False), ("smatch", True)):
            env = dict(self.env, FIXTURE_DIAGNOSTIC="",
                       FIXTURE_STEPS=json.dumps(["core/sample.c"] * 2))
            if missing:
                env["FIXTURE_BUILD_OUTPUT"] = "  CHECK   core/sample.c"
            result = subprocess.run([KIT / "osa-k", "run", tool], env=env, cwd=self.root,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 2 if missing else 0, result.stdout + result.stderr)
            record, = (self.root / ".osa-k/reports").glob(f"run-*/reports/{tool}/run.json")
            sources = json.loads((record.parent / "sources.json").read_text())
            self.assertEqual(sources["completed"], [] if missing else ["src/core/sample.c"])
            self.assertIn(f"Unique C files completed: {int(not missing)}", result.stdout)
            self.assertEqual(json.loads(record.read_text())["coverage"],
                             dict(unit="translation_unit", selected=2 + int(missing),
                                  completed=2, failed=int(missing), excluded=0))

    def test_completed_check_without_diagnostics_succeeds(self):
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                result = self.run_driver(
                    tool, "src/core/sample.c",
                    env=dict(self.env, FIXTURE_DIAGNOSTIC=""),
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("Source findings: 0", result.stdout)
                self.assert_preserved()

    def test_invalid_inputs_do_not_run_make_or_modify_files(self):
        for args in (("sparse", "--base", "HEAD"),
                     ("smatch", "--commits", "HEAD"),
                     ("sparse", "src/missing.c"), ("unsupported", "core/sample.c")):
            with self.subTest(args=args):
                result = self.run_driver(*args)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(self.calls.exists())
                self.assert_preserved()

    def test_native_failure_blocks_even_when_make_succeeds(self):
        for tool in ("sparse", "smatch"):
            for status in ("7", "139"):
                result = self.run_driver(
                    tool,
                    env=dict(self.env, FIXTURE_CHECKER_STATUS=status))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("Checker exit status " + status, result.stdout)
                summary = json.loads((self.root / f".osa-k/{tool}.json").read_text())
                self.assertEqual(summary["make_status"], 0)
                self.assertEqual(summary["state"], "incomplete")

    def test_missing_repeated_and_unknown_check_steps_fail_in_all_modes(self):
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        for tool in ("sparse", "smatch"):
            for missing in ("core/sample.c", "core/untracked.c"):
                for args in ((), ("src/core/sample.c",)):
                    result = self.run_driver(tool, *args, env=dict(
                        self.env, FIXTURE_STEPS=json.dumps(["core/sample.c", missing]),
                        FIXTURE_MISSING_RECORD=missing))
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("Missing checker record", result.stdout)

    def test_parallel_results_are_checked_and_previous_runs_cannot_fill_gaps(self):
        other = self.source.with_name("other.c")
        other.write_text("int other;\n")
        self.commit_source("additional input")
        for tool in ("sparse", "smatch"):
            self.executable(self.bin / tool, """
import os, sys, time
for i in range(10):
    os.write(2, (sys.argv[-1] + ':1: warning: parallel diagnostic\\n').encode())
    time.sleep(0.002)
""")
            steps = json.dumps(["core/sample.c", "core/other.c"])
            result = self.run_driver(tool,
                                      env=dict(self.env, FIXTURE_STEPS=steps))
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            summary_path = self.root / f".osa-k/{tool}.json"
            first = json.loads(summary_path.read_text())
            self.assertEqual(first["findings"], 20)
            self.assertEqual(first["check_steps"], 2)
            result = self.run_driver(tool, env=dict(
                self.env, FIXTURE_STEPS=steps, FIXTURE_MISSING_RECORD="core/other.c"))
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            second = json.loads(summary_path.read_text())
            self.assertNotEqual(first["records"], second["records"])
            self.assertTrue(Path(first["records"]).is_dir())
            self.assertEqual(second["checker_records"], 1)
            self.assertEqual(second["findings"], 10)
            self.assertEqual(second["not_built"], [])
            self.assertIn("Missing checker record", result.stdout)

    def test_an_extra_check_cannot_escape_the_project(self):
        alias = self.root / "src/link.c"
        alias.symlink_to(self.root.parent / "outside.c")
        for path in ("../../outside.c", "link.c"):
            result = self.run_driver("sparse", env=dict(
                self.env, FIXTURE_BUILD_OUTPUT=f"  CHECK {path}"))
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("CHECK outside project", result.stdout)

    def test_interrupted_or_corrupted_record_cannot_pass_driver(self):
        self.executable(self.bin / "make", """
import json
import subprocess, os
from pathlib import Path
print('  CHECK core/sample.c')
import shlex, sys
command = shlex.split(next(arg.removeprefix("CHECK=") for arg in sys.argv if arg.startswith("CHECK=")))
request = json.loads(Path(command[command.index("--request") + 1]).read_text())
directory = Path(request["records"])
row = {'tool': os.environ['FIXTURE_TOOL'], 'directory': str(Path.cwd()),
       'file': str(Path(os.environ['FIXTURE_CALLS']).parent / 'src/core/sample.c'),
       'skipped': None,
       'arguments': [request['binary'], 'core/sample.c'],
       'state': 'started', 'returncode': None}
text = json.dumps(row) if os.environ['FIXTURE_VALID'] == '1' else '{'
(directory / 'check.json').write_text(text)
(directory / 'check.log').write_text('partial checker output')
""")
        for tool in ("sparse", "smatch"):
            for valid in ("0", "1"):
                result = self.run_driver(tool, env=dict(
                    self.env, FIXTURE_TOOL=tool, FIXTURE_VALID=valid))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("Unfinished" if valid == "1" else "Invalid checker", result.stdout)

    def test_probe_native_failure_is_not_hidden_by_success_token(self):
        self.executable(self.kernel / "scripts/checker-valid.sh", """
import subprocess, sys
subprocess.run([*sys.argv[1:], '/tmp/external-probe.c'])
print('1')
""")
        for tool in ("sparse", "smatch"):
            result = self.run_driver(tool, env=dict(
                self.env, FIXTURE_CHECKER_STATUS="7"))
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("Module build was not started", result.stdout)
            self.assertFalse(self.calls.exists())

    def test_internal_kbuild_probe_is_recorded_outside_source_coverage(self):
        self.executable(self.bin / "make", """
import os, shlex, subprocess, sys
from pathlib import Path
root = Path(os.environ['FIXTURE_CALLS']).parent
command = shlex.split(next(arg.removeprefix('CHECK=') for arg in sys.argv
                          if arg.startswith('CHECK=')))
subprocess.run([*command, '/tmp/internal-checker-probe.c'])
print('  CHECK core/sample.c', flush=True)
subprocess.run([*command, str(root / 'src/core/sample.c')])
""")
        for tool in ("sparse", "smatch"):
            self.executable(self.bin / tool, """
import os, sys
status = int(os.environ['FIXTURE_PROBE_STATUS']) if sys.argv[-1].startswith('/tmp/internal-') else 0
sys.exit(status)
""")
            for status in ("0", "7"):
                result = self.run_driver(tool, env=dict(
                    self.env, FIXTURE_PROBE_STATUS=status))
                self.assertEqual(result.returncode, 2 if status == "7" else 0,
                                 result.stdout + result.stderr)
                summary = json.loads((self.root / f".osa-k/{tool}.json").read_text())
                self.assertEqual(summary["check_steps"], 1)
                self.assertEqual(summary["checker_records"], 1)
                self.assertEqual(len(list(Path(summary["records"]).rglob("probe/*.json"))), 1)

    def test_zero_status_frontend_truncation_blocks_both_tools(self):
        for tool in ("sparse", "smatch"):
            for text in ("core/sample.c:1: warning: too many warnings",
                         "core/sample.c:1: error: Expected token"):
                result = self.run_driver(tool, env=dict(
                    self.env, FIXTURE_DIAGNOSTIC=text))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                summary = json.loads((self.root / f".osa-k/{tool}.json").read_text())
                self.assertEqual(summary["frontend_errors"], [text])
                self.assertEqual(summary["coverage"]["completed_units"], 0)

    def test_check_path_spellings_and_duplicate_invocations(self):
        for tool in ("sparse", "smatch"):
            steps = json.dumps(["core/sample.c", "./core/sample.c", str(self.source)])
            result = self.run_driver(tool,
                                      env=dict(self.env, FIXTURE_STEPS=steps))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            summary = json.loads((self.root / f".osa-k/{tool}.json").read_text())
            self.assertEqual(summary["check_steps"], 3)
            self.assertEqual(summary["checker_records"], 3)

    def test_selecting_a_file_does_not_limit_the_physical_build(self):
        self.source.with_suffix(".h").touch()
        other = self.source.with_name("other.c")
        other.touch()
        env = dict(self.env, FIXTURE_STEPS=json.dumps(["core/sample.c", "core/other.c"]))
        for target in ("core/sample.c", "core/sample.h"):
            result = self.run_driver("sparse", "src/" + target, env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Execution scope: full Kbuild", result.stdout)
            self.assertIn(f"Diagnostic selection: src/{target}", result.stdout)
            self.assertIn("Physical checker calls completed: 2/2", result.stdout)
            elected = "1/1" if target.endswith(".c") else "0/0"
            self.assertIn(f"Translation units completed: {elected}", result.stdout)
            self.assertEqual("Requested C files completed: 1/1" in result.stdout, target.endswith(".c"))
            self.assertEqual("Headers in scope: 1 (inclusion not verified)" in result.stdout,
                             target.endswith(".h"))

    def test_partial_failure_does_not_complete_a_repeated_source(self):
        self.executable(self.bin / "sparse", """
import sys
sys.exit(2 if sys.argv[-1].startswith('./') else 0)
""")
        steps = json.dumps(["core/sample.c", "./core/sample.c"])
        result = self.run_driver("sparse", "src/core/sample.c", env=dict(self.env, FIXTURE_STEPS=steps))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Translation units completed: 1/2", result.stdout)
        self.assertIn("Unique C files completed: 0", result.stdout)
        self.assertIn("Requested C files completed: 0/1", result.stdout)
