"""Exercise native checker evidence without compiling or running kernel code."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from osa_k.analyzers.sparse_smatch.records import DIAGNOSTIC, diagnostic_kind, read_records
from tests.fixtures.project import checker, copy_config


class CheckerRecordsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="osa-k-checker-records-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        copy_config(self.root)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}")
        self.source = self.root / "src/sample.c"
        self.source.write_text("int sample;\n")

    def native(self, tool, source):
        path = self.bin / tool
        path.write_text(f"#!{sys.executable}\n" + source)
        path.chmod(0o755)

    def command(self, tool):
        return [*checker(self.root, tool, self.root / tool), "-D__KERNEL__", str(self.source)]

    def test_separate_parallel_streams_and_native_status(self):
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                directory = self.root / tool
                directory.mkdir()
                self.native(tool, """
import os, sys, time
for i in range(10):
    os.write(1, (os.environ['LABEL'] + ': stdout\\n').encode())
    time.sleep(0.002)
    os.write(2, (os.environ['LABEL'] + ': stderr\\n').encode())
sys.exit(int(os.environ['STATUS']))
""")
                processes = [subprocess.Popen(
                    self.command(tool), env=dict(self.env,
                                                 LABEL=label, STATUS=status),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                ) for label, status in (("first", "0"), ("second", "7"))]
                for process, status in zip(processes, (0, 7), strict=True):
                    self.assertEqual(process.communicate(timeout=10), (b"", b""))
                    self.assertEqual(process.returncode, status)
                rows, failures = read_records(directory, tool, str(self.bin / tool))
                self.assertEqual(len(rows), 2)
                self.assertEqual(len(failures), 1)
                self.assertEqual({row['returncode'] for row in rows}, {0, 7})
                for row in rows:
                    label = "second" if row["returncode"] else "first"
                    self.assertEqual(row["file"], str(self.source))
                    self.assertEqual(row["arguments"], [str(self.bin / tool), "-D__KERNEL__",
                                                        "-fmax-warnings=unlimited", str(self.source)])
                    self.assertEqual(row["log"].read_text(),
                                     (f"{label}: stdout\n{label}: stderr\n") * 10)

    def test_interruption_retains_started_record_and_partial_output(self):
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                directory = self.root / tool
                directory.mkdir()
                self.native(tool, "import os, time\n"
                            "os.write(2, b'partial output\\n')\ntime.sleep(60)\n")
                process = subprocess.Popen(
                    self.command(tool), env=self.env,
                    start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
                try:
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        logs = list(directory.glob("*.log"))
                        if logs and logs[0].read_bytes():
                            break
                        time.sleep(0.01)
                    else:
                        self.fail("native tool did not produce output")
                    os.killpg(process.pid, signal.SIGKILL)
                    process.communicate(timeout=5)
                    rows, failures = read_records(directory, tool, str(self.bin / tool))
                    self.assertEqual(len(rows), 1)
                    self.assertIsNone(rows[0]["returncode"])
                    self.assertEqual(rows[0]["state"], "started")
                    self.assertEqual(rows[0]["log"].read_bytes(), b"partial output\n")
                    self.assertIn("Unfinished", failures[0])
                finally:
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.communicate()

    def test_native_signal_is_preserved_as_failure(self):
        for tool in ("sparse", "smatch"):
            directory = self.root / tool
            directory.mkdir()
            self.native(tool, "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n")
            result = subprocess.run(self.command(tool), env=self.env, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 128 + signal.SIGKILL)
            rows, failures = read_records(directory, tool, str(self.bin / tool))
            self.assertEqual(rows[0]["returncode"], -signal.SIGKILL)
            self.assertEqual(len(failures), 1)

    def test_malformed_records_fail_closed(self):
        for tool in ("sparse", "smatch"):
            directory = self.root / tool
            directory.mkdir()
            for index, text in enumerate(("{", "[]", json.dumps({"tool": tool}))):
                (directory / f"{index}.json").write_text(text)
            rows, failures = read_records(directory, tool, str(self.bin / tool))
            self.assertFalse(rows)
            self.assertEqual(len(failures), 3)

    def test_frontend_errors_and_smatch_source_errors_are_distinct(self):
        def classify(line, tool):
            return diagnostic_kind(DIAGNOSTIC.match(line), tool)

        for tool in ("sparse", "smatch"):
            for line in ("a.c:1: error: bad token", "error: cannot open file",
                         "a.c:2: warning: too many warnings"):
                self.assertEqual(classify(line, tool), "frontend")
            self.assertEqual(classify("a.c:1: warning: error: quoted", tool), "finding")
            self.assertIsNone(classify("a.c:1: note: error: quoted", tool))
            self.assertEqual(classify("a.c:1 fn() error: null pointer", tool),
                             "finding" if tool == "smatch" else "frontend")


if __name__ == "__main__":
    unittest.main()
