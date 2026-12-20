"""Exercise sparse_smatch driver behavior in temporary sample repositories."""

import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from tests.requirements import KBUILD_TOOLS
from tests.fixtures.driver import DriverTest
from tests.fixtures.project import KIT


class SparseSmatchRunnerCase(DriverTest):
    temporary_prefix = "osa-k-sparse-smatch-"

    pahole_warning = (
        "warning: pahole version differs from the one used to build the kernel\n"
        "  The kernel was built with: 130\n"
        "  You are using:             132")

    def setUp(self):
        super().setUp()
        self.kbuild = self.root / "src/Kbuild"
        self.kbuild.write_text("obj-m := fixture.o\nfixture-y := core/sample.o\n")
        self.init_repository()
        self.kbuild.write_text(self.kbuild.read_text() + "# Staged fixture change.\n")
        self.git("add", "src/Kbuild")
        self.kbuild.write_text(self.kbuild.read_text() + "# Unstaged fixture change.\n")
        self.backup = self.root / "src/Kbuild_old"
        self.backup.write_text("user-owned backup\n")
        self.object = self.root / "src/core/sample.o"
        self.object.write_bytes(b"existing object fixture\n")
        self.contents = {path: path.read_bytes() for path in
                         (self.kbuild, self.backup, self.object, self.source)}
        self.index = self.git("write-tree")
        for command in KBUILD_TOOLS:
            executable = shutil.which(command)
            if not executable:
                self.skipTest(f"{command} is not installed")
            (self.bin / command).symlink_to(executable)
        self.env["PATH"] = str(self.bin)
        self.kernel = self.root / "kernel"
        (self.kernel / "scripts").mkdir(parents=True)
        self.env["KERNEL_BUILD"] = str(self.kernel)
        data = self.root / "smatch data"
        data.mkdir()
        (data / "kernel.unreachable.turn_off").write_text("BUG\npanic\n")
        self.env["SMATCH_DATA_DIR"] = str(data)
        for tool in ("sparse", "smatch"):
            self.executable(self.bin / tool, """
import os, sys
if os.environ.get("FIXTURE_STDOUT"):
    print(os.environ["FIXTURE_STDOUT"])
if os.environ.get("FIXTURE_DIAGNOSTIC"):
    print(os.environ["FIXTURE_DIAGNOSTIC"], file=sys.stderr)
sys.exit(int(os.environ.get("FIXTURE_CHECKER_STATUS", "0")))
""")
        self.executable(self.bin / "make", """
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

root = Path(os.environ["FIXTURE_CALLS"]).parent
with open(os.environ["FIXTURE_CALLS"], "a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
if "clean" in sys.argv:
    (root / "src/core/sample.o").unlink(missing_ok=True)
if os.environ.get("FIXTURE_WAIT"):
    time.sleep(30)
skipped = os.environ.get("FIXTURE_SKIP_CHECK")
if skipped == "unavailable":
    print("Makefile:1305: C=2 specified, but sparse is not available or not up to date",
          file=sys.stderr)
if not skipped:
    command = shlex.split(next(arg.removeprefix("CHECK=") for arg in sys.argv
                              if arg.startswith("CHECK=")))
    steps = json.loads(os.environ.get("FIXTURE_STEPS", '["core/sample.c"]'))
    processes = []
    for source in steps:
        print("  CHECK   " + source, flush=True)
        if os.environ.get("FIXTURE_MISSING_RECORD") == source:
            continue
        processes.append(subprocess.Popen([*command, source], cwd=root / 'src'))
    for process in processes:
        process.wait()  # Deliberately emulate Kbuild losing native failures.
if os.environ.get("FIXTURE_BUILD_OUTPUT"):
    print(os.environ["FIXTURE_BUILD_OUTPUT"])
sys.exit(int(os.environ.get("FIXTURE_MAKE_STATUS", "0")))
""")

    def run_checker(self, tool, *args, env=None):
        from tests.fixtures.project import checker

        records = self.root / "records"
        records.mkdir(exist_ok=True)
        self.checker_records = records
        env = self.env if env is None else env
        with patch.dict("os.environ", env, clear=True):
            command = checker(self.root, tool, records)
        return subprocess.run([*command, *args], cwd=self.root / "src",
                              env=env, capture_output=True, text=True, timeout=30)

    def assert_checker(self, tool, arguments):
        command = next(arg.removeprefix("CHECK=") for arg in arguments
                       if arg.startswith("CHECK="))
        actual = shlex.split(command)
        self.assertTrue(Path(actual[0]).samefile(sys.executable))
        self.assertEqual(actual[1:5], ["-B", str(KIT / "osa_k/__main__.py"), "_check", "--request"])
        request = json.loads(Path(actual[5]).read_text())
        self.assertEqual(request["analyzer"], tool)
        self.assertEqual(request["root"], str(self.root))
        self.assertFalse(request["probe"])
        self.assertTrue(Path(request["records"]).is_dir())
        if tool == "smatch":
            self.assertTrue(actual[-1].startswith("--data="), actual)
            self.assertFalse(Path(actual.pop().removeprefix("--data=")).exists())
        self.assertEqual(actual[6:], ["-p=kernel"] if tool == "smatch" else [])

    def assert_preserved(self):
        for path, content in self.contents.items():
            self.assertTrue(path.exists(), str(path))
            self.assertEqual(path.read_bytes(), content, str(path))
        self.assertEqual(self.git("write-tree"), self.index)
