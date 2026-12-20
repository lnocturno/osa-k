"""Exercise sparse_smatch lifecycle in an isolated checkout."""

import json
import os
import signal
import subprocess
import time

from tests.fixtures.project import KIT

from .fixture import SparseSmatchRunnerCase


class SparseSmatchRunnerLifecycleTest(SparseSmatchRunnerCase):
    def test_shared_checkout_serializes_sparse_and_smatch_builds(self):
        self.executable(self.bin / "make", """
import os, shlex, subprocess, sys, time
from pathlib import Path
root = Path(os.environ['FIXTURE_CALLS']).parent
marker = root / 'active-build'
with marker.open('x'):
    print('  CHECK core/sample.c', flush=True)
    command = shlex.split(next(arg.removeprefix('CHECK=') for arg in sys.argv
                              if arg.startswith('CHECK=')))
    subprocess.run([*command, 'core/sample.c'], cwd=root / 'src', check=True)
    time.sleep(0.1)
marker.unlink()
""")
        processes = [subprocess.Popen(
            [*self.command(tool)],
            env=self.env, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True,
        ) for tool in ("sparse", "smatch")]
        for process in processes:
            stdout, stderr = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, stdout + stderr)

    def test_scope_skips_and_inactive_sources_are_explicit(self):
        for tool in ("sparse", "smatch"):
            steps = json.dumps(["core/sample.c", "sample.mod.c", "vendor/vendor.c"])
            result = self.run_driver(tool, env=dict(
                self.env, FIXTURE_STEPS=steps, FIXTURE_MISSING_RECORD="vendor/vendor.c"))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            summary = json.loads((self.root / f".osa-k/{tool}.json").read_text())
            self.assertEqual(summary["check_steps"], 1)
            self.assertEqual(summary["checker_records"], 2)
        inactive = self.source.with_name("inactive.c")
        inactive.write_text("int inactive;\n")
        for tool in ("sparse", "smatch"):
            result = self.run_driver(tool, "src/core/inactive.c")
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("Requested C source was not built", result.stdout)
        self.assertIn("Selected C files not observed in this build: 1", result.stdout)
        self.assertIn("Requested C files completed: 0/1", result.stdout)
        self.assertIn("Translation units completed: 0/1", result.stdout)
        self.assertIn("core/inactive.c", result.stdout)
        summary = json.loads((self.root / ".osa-k/sparse.json").read_text())
        self.assertEqual(summary["not_built"], ["src/core/inactive.c"])

    def test_report_distinguishes_completed_checks_from_scope_skips(self):
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                steps = json.dumps(["core/sample.c", "sample.mod.c", "vendor/vendor.c"])
                message = "core/sample.c:1: warning: retained finding"
                result = self.run_driver(tool, env=dict(
                    self.env, FIXTURE_STEPS=steps, FIXTURE_DIAGNOSTIC=message))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                directory = self.root / ".osa-k"
                raw = (directory / f"{tool}.log").read_text()
                self.assertIn(f"CHECKER {self.source} (complete, exit 0)", raw)
                self.assertIn("SKIPPED ", raw)
                self.assertIn("sample.mod.c (policy exclusion: Generated module metadata.)", raw)
                self.assertIn("vendor/vendor.c (policy exclusion: External sources.)", raw)
                self.assertEqual((directory / f"{tool}.selected.log").read_text(),
                                 message + "\n")
                summary = json.loads((directory / f"{tool}.json").read_text())
                self.assertEqual(summary["coverage"]["completed_files"], 1)
                self.assertEqual(summary["coverage"]["skipped"],
                                 {"policy exclusion": 2})
                self.assertEqual(summary["coverage"]["checker_failures"], 0)
                self.assertEqual(summary["coverage"]["record_failures"], 0)

    def test_summary_reports_completion_for_each_status(self):
        for tool in ("sparse", "smatch"):
            for diagnostic, status in (("", 0), ("core/sample.c:1: warning: finding", 1),
                                       ("other.c:1: error: frontend failure", 2)):
                env = dict(self.env, FIXTURE_DIAGNOSTIC=diagnostic,
                           FIXTURE_BUILD_OUTPUT=self.pahole_warning)
                local = self.run_driver(tool, env=env)
                path = self.root / f".osa-k/{tool}.summary.log"
                summary = path.read_text()
                self.assertEqual(local.returncode, status, local.stdout + local.stderr)
                self.assertEqual(local.stdout, summary)
                self.assertIn(f"Unique C files completed: {int(status != 2)}", summary)
                self.assertIn("Headers in scope: 0 (inclusion not verified)", summary)
                self.assertNotIn("selected headers checked through consumers", summary)

    def test_early_failure_uses_a_fresh_managed_report(self):
        cache = self.root / ".osa-k"
        cache.mkdir(parents=True, exist_ok=True)
        for tool in ("sparse", "smatch"):
            previous = cache / f"{tool}.summary.log"
            previous.write_text("stale success\n")
            result = subprocess.run([KIT / "osa-k", "run", tool, "src/missing.c"],
                                    env=self.env, cwd=self.root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            record, = (cache / "reports").glob(f"run-*/reports/{tool}/run.json")
            self.assertEqual(json.loads(record.read_text())["outcome"], "incomplete")
            self.assertNotIn("stale success", record.with_name("summary.log").read_text())
            self.assertEqual(previous.read_text(), "stale success\n")

    def test_signal_preserves_sources_index_backup_and_build_artifacts(self):
        process = subprocess.Popen(
            [*self.command("sparse"), "src/core/sample.c"],
            env=dict(self.env, FIXTURE_WAIT="1"), cwd=self.root,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 5
            while (not self.calls.exists() and process.poll() is None
                   and time.monotonic() < deadline):
                time.sleep(0.01)
            self.assertTrue(self.calls.exists(), "make fixture was not started")
            os.killpg(process.pid, signal.SIGTERM)
            process.communicate(timeout=5)
            self.assertNotEqual(process.returncode, 0)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
        self.assert_preserved()
