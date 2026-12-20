"""Check that cancellation stops owned processes and discards partial results."""

import fcntl
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.fixtures.project import KIT, copy_config


class CancellationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_registered_command_stops_its_children_and_releases_the_lock(self):
        self.source = self.root / "src/core/sample.c"
        self.source.parent.mkdir(parents=True)
        self.source.touch()
        self.entry = {"directory": str(self.source.parent), "file": str(self.source),
                      "arguments": ["cc", "-DVALUE=1", "-c", str(self.source)]}
        self.database = self.root / "compile_commands.json"
        self.database.write_text(json.dumps([self.entry]))
        copy_config(self.root)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        path = self.root / "scripts/analyzers/project.json"
        project = json.loads(path.read_bytes())
        project["ops"] = dict(commands={"compile_commands": {
            "command": ["make", "{output}", "{log}", "{scope}"],
            "lock": "build/export.lock",
        }})
        path.write_text(json.dumps(project))
        before = self.database.read_bytes()
        self.cancel("make", "run", "cppcheck", "src/core/sample.c", "--root", self.root)
        self.assertEqual(self.database.read_bytes(), before)
        folder, = (self.root / ".osa-k/reports").glob("run-*")
        index = json.loads((folder / "result.json").read_bytes())
        self.assertEqual((index["status"], index["reports"]), (143, []))
        export = json.loads((folder / "compilation/export.json").read_bytes())
        self.assertEqual(export["state"], "interrupted")
        with (self.root / "build/export.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_interrupted_fetch_stops_transfers_and_discards_staging(self):
        parent = self.root / "output"
        self.cancel("curl", "fetch", "checkpatch", "--revision", "a" * 40, "--output", parent / "snapshot")
        self.assertEqual(list(parent.iterdir()), [])

    def cancel(self, tool, *args):
        binary = self.root / "bin"
        binary.mkdir()
        executable = binary / tool
        executable.write_text(f"#!{sys.executable}\n" + '''
import os, signal, subprocess, sys, time
from pathlib import Path
root = Path(os.environ['COLLECTOR_TEST_ROOT'])
signal.signal(signal.SIGTERM, signal.SIG_IGN)
if os.environ.get('COLLECTOR_TEST_CHILD') != '1':
    subprocess.Popen([sys.executable, __file__],
                     env=dict(os.environ, COLLECTOR_TEST_CHILD='1'))
(root / ('ready-' + str(os.getpid()))).touch()
while True:
    time.sleep(1)
''')
        executable.chmod(0o755)
        process = subprocess.Popen(
            [sys.executable, "-B", str(KIT / "osa-k"), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=dict(os.environ, PATH=str(binary) + os.pathsep + os.environ['PATH'],
                     PYTHONPATH=str(KIT), COLLECTOR_TEST_ROOT=str(self.root)))
        descriptors = []
        try:
            deadline = time.monotonic() + 10
            while len(list(self.root.glob('ready-*'))) != 2:
                self.assertIsNone(process.poll(), 'runner exited before the command started')
                self.assertLess(time.monotonic(), deadline, 'child process did not start')
                time.sleep(0.01)
            for marker in self.root.glob('ready-*'):
                descriptors.append(os.pidfd_open(int(marker.name.removeprefix('ready-'))))
            process.send_signal(signal.SIGTERM)
            stdout, stderr = process.communicate(timeout=15)
            self.assertEqual(process.returncode, 143, stdout + stderr)
            for descriptor in descriptors:
                self.assertEqual(select.select([descriptor], [], [], 1)[0], [descriptor],
                                 'child process survived cancellation of the common runner')
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
                process.communicate(timeout=15)
            for descriptor in descriptors:
                if not select.select([descriptor], [], [], 0)[0]:
                    signal.pidfd_send_signal(descriptor, signal.SIGKILL)
                os.close(descriptor)


if __name__ == "__main__":
    unittest.main()
