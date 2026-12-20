"""Use the public registration and a real Make process without a project Python host."""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

from osa_k.project import discover
from osa_k.runtime.process import ToolError
from tests.fixtures.project import CONFIG, KIT


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="build fixture "))).resolve()
        shutil.copytree(KIT / "examples/compiled", self.root, dirs_exist_ok=True)
        self.manifest = self.root / CONFIG / "project.json"
        self.data = json.loads(self.manifest.read_bytes())
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.commands = {
            "build_context": {"command": ["make", "--no-print-directory", "-s", "context"]},
            "compile_commands": {"command": ["make", "export-db", "SCOPE={scope}", "DB={output}",
                                             "LOG={log}"]},
        }

    def register(self):
        self.data["ops"] = dict(commands=self.commands)
        self.manifest.write_text(json.dumps(self.data))
        return discover(self.root).ops

    def test_build_context_and_one_combined_export_from_make(self):
        ops = self.register()
        (self.manifest.parent / "project_ops.py").unlink()
        Draft202012Validator(json.loads((KIT / "schemas/project.schema.json").read_bytes())).validate(self.data)
        (self.root / "Makefile").write_text(
            "context:\n\t@echo '{\"environment\":{\"CC\":\"cc\"},\"metadata\":{}}'\n"
            "export-db:\n\t@echo building\n\t@python3 export.py\n")
        (self.root / "export.py").write_text("""
import json, os
from pathlib import Path
env = os.environ
assert env["BUILD_JOBS"] == "3" and env["CC"] == "cc"
rows = [dict(directory=str(Path.cwd()), file="src/library.c", arguments=[env["CC"], "-c", "src/library.c"])]
Path(env["DB"]).write_text(json.dumps(dict(scope=env["SCOPE"], commands=[dict(target="library", entry=rows[0])])))
Path(env["LOG"]).write_text("current")
""")
        ops.check_commands()
        output = self.root / "public db.json"
        command = [KIT / "osa-k", "project", "compile-commands", "--root", self.root,
                   "--jobs", "3", "--format", "json", "--scope", "library", "--output", output]
        proc = subprocess.run(command, capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["command_targets"], ["library"])
        self.assertIn("building", proc.stderr)
        before = output.read_bytes()
        with (self.root / "Makefile").open("a") as stream:
            stream.write("\t@false\n")
        self.assertEqual(subprocess.run(command, capture_output=True, timeout=20).returncode, 2)
        self.assertEqual(output.read_bytes(), before)

    def test_manifest_identity(self):
        ops = self.register()
        ops.check_commands()
        self.manifest.write_text("{}")
        with self.assertRaisesRegex(ValueError, "changed after planning"):
            ops.build_context()

    def test_checker_arguments_lock_jobserver_log_and_status(self):
        (self.root / "driver.py").write_text("""
import fcntl, json, os, sys
from pathlib import Path
with Path("locks/build").open() as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        pass
    else:
        sys.exit(9)
for descriptor in os.environ["MAKEFLAGS"].split("=")[1].split(","):
    os.fstat(int(descriptor))
print(json.dumps(sys.argv[1:]))
sys.exit(7)
""")
        checker = ["checker", "--request", "a path with spaces", "a'b", ";"]
        log = self.root / "log"
        read, write = os.pipe()
        for fd in (read, write):
            self.addCleanup(os.close, fd)
            os.set_inheritable(fd, True)
        with patch.dict(os.environ, MAKEFLAGS=f"--jobserver-auth={read},{write}"):
            for field in ("CHECK={checker}", "{checker}"):
                self.commands = {"kbuild_check": dict(command=[sys.executable, "driver.py", field],
                                                       lock="locks/build")}
                log.write_text("probe\n")
                self.assertEqual(self.register().kbuild_check([(self.root, checker, log)]), [7])
                probe, row = log.read_text().splitlines()
                self.assertEqual(probe, "probe")
                args = json.loads(row)
                self.assertEqual(shlex.split(args[0].removeprefix("CHECK=")) if "=" in field else args, checker)

    def test_validate_rejects_bad_templates_without_executing_builds(self):
        self.commands = {"build_context": {"command": ["./missing"]}}
        with self.assertRaises(ToolError) as caught:
            self.register().check_commands()
        error = caught.exception
        self.assertEqual((error.kind, error.state, error.name),
                         ("project_dependency", "missing", "ProjectOps.build_context"))
        self.assertIn("./missing", str(error))
        for name, spec in (("bad", {"command": ["true"]}), ("build_context", {"command": []}),
                           ("compile_commands", {"command": ["make", "{output}"]}),
                           ("kbuild_check", {"command": ["{checker}"]}),
                           ("kbuild_check", {"command": ["make", "{checker[0]}"]}),
                           ("build_context", {"command": ["make", "{log}"]}),
                           ("build_context", {"command": ["make"], "lock": "../outside"})):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                self.commands = {name: spec}
                self.register()
