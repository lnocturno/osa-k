"""Exercise checkpatch output in an isolated checkout."""

import json
import os
import pty
import selectors
import subprocess

from tests.fixtures.checkpatch import stub
from .fixture import CheckpatchScanCase


class CheckpatchScanOutputTest(CheckpatchScanCase):
    def test_summary_matches_stdout_in_all_modes(self):
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        for args in ((), (self.source,), ("--base", "HEAD")):
            for status in ("0", "1", "2"):
                env = dict(self.env, FIXTURE_STATUS=status)
                local = self.run_driver("checkpatch", *args, env=env)
                path = self.root / ".osa-k/checkpatch.summary.log"
                summary = path.read_text()
                expected = int(bool(int(status))) if "--base" in args else int(status)
                self.assertEqual(local.returncode, expected, local.stderr)
                self.assertEqual(local.stdout, summary)
                if status == "1":
                    self.assertIn("1 active errors / 0 warnings / 0 checks", summary)
                    self.assertIn("1 error: [FIXTURE]", summary)
                    self.assertIn("ERROR:FIXTURE: fixture error", summary)
                elif status == "2":
                    self.assertIn("failed without active diagnostics", summary)

    def test_scan_announces_inputs_before_checker_finishes(self):
        release = self.root / "release"
        stub(self.bin, """
import os, sys, time
from pathlib import Path
deadline = time.monotonic() + 5
while not Path(os.environ["FIXTURE_RELEASE"]).exists():
    if time.monotonic() > deadline:
        sys.exit(99)
    time.sleep(0.01)
print("ERROR:FIXTURE: fixture error")
sys.exit(7)
""")
        process = subprocess.Popen(
            self.command("checkpatch"), cwd=self.root,
            env=dict(self.env, FIXTURE_RELEASE=str(release)),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stderr, selectors.EVENT_READ)
                self.assertTrue(selector.select(timeout=5), "scan did not announce its inputs")
            announcement = process.stderr.readline()
            self.assertIn("Checkpatch: 1 files", announcement)
            self.assertIn(f"Full report: {self.root}/.osa-k/checkpatch.out",
                          process.stderr.readline())
            self.assertIsNone(process.poll())
            release.touch()
            stdout, stderr = process.communicate(timeout=5)
            self.assertEqual(process.returncode, 7, stdout + stderr)
            report = self.root / ".osa-k/checkpatch.out"
            self.assertEqual(report.read_bytes(), b"ERROR:FIXTURE: fixture error\n")
        finally:
            release.touch()
            if process.poll() is None:
                process.terminate()
            process.communicate(timeout=5)

    def test_scan_keeps_report_uncolored_when_started_from_terminal(self):
        master, slave = pty.openpty()
        try:
            result = subprocess.run(
                self.command("checkpatch"), cwd=self.root,
                env=dict(self.env, FIXTURE_STATUS="0"),
                stdout=slave, stderr=subprocess.PIPE, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            arguments = json.loads(self.calls.read_text().splitlines()[0])
            self.assertIn("--color=never", arguments)
        finally:
            os.close(slave)
            os.close(master)

    def test_warnings_are_counted_and_preserved_in_native_output(self):
        report = "WARNING:TEST: unused value\n\nWARNING:TEST: missing newline\n"
        stub(self.bin,
                        f"print({report!r}, end='')\n"
                        "emit([('WARNING', 'TEST', 'unused value'), ('WARNING', 'TEST', 'missing newline')])\nsys.exit(1)")
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        for args in ((), (self.source,), ("--base", "HEAD")):
            with self.subTest(args=args):
                result = self.run_driver("checkpatch", *args)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                if not args:
                    self.assertIn("0 active errors / 2 warnings / 0 checks", result.stdout)
                self.assertEqual((self.root / ".osa-k/checkpatch.out").read_text(), report)

    def test_diff_reports_preserve_both_streams_and_link_to_log(self):
        self.source.write_text(self.source.read_text() + "/* Changed fixture. */\n")
        stub(self.bin, """
import sys
emit([("WARNING", "TEST", "stdout diagnostic")])
print("WARNING:TEST: stdout diagnostic", flush=True)
print("ERROR: stderr diagnostic", file=sys.stderr)
sys.exit(7)
""")
        for option in ((), ("--verbose",)):
            result = self.run_driver("checkpatch", "--base", "HEAD", *option)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            report = self.root / ".osa-k/checkpatch.out"
            self.assertIn("stdout diagnostic", report.read_text())
            self.assertIn("WARNING:TEST: stdout diagnostic", result.stdout)
            self.assertIn("0 active errors / 1 warnings / 0 checks", result.stdout)
            self.assertIn("stderr diagnostic", result.stdout)
            self.assertIn(f"Full report: {report}", result.stderr)
            self.assertEqual("  $ " in result.stderr, bool(option))
