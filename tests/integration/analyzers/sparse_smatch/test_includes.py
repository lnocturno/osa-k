"""Keep project checker headers ordered, reproducible and out of kernel probes."""

import hashlib
import json
import subprocess

from tests.fixtures.project import KIT
from .fixture import SparseSmatchRunnerCase


class CheckerIncludesTest(SparseSmatchRunnerCase):
    def setUp(self):
        super().setUp()
        self.headers = ["scripts/first model.h", "scripts/second.h"]
        for path in self.headers:
            (self.root / path).write_text(f"/* {path} */\n")
        manifest = self.isolated_settings() / "project.json"
        data = json.loads(manifest.read_text())
        data["checker_includes"] = [{"path": name, "reason": "Fixture."} for name in self.headers]
        manifest.write_text(json.dumps(data))

    def test_only_module_calls_receive_ordered_headers(self):
        self.executable(self.kernel / "scripts/checker-valid.sh", """
import subprocess, sys
subprocess.run([*sys.argv[1:], '/tmp/explicit-probe.c'], check=True)
print('1')
""")
        self.executable(self.bin / "make", """
import os, shlex, subprocess, sys
command = shlex.split(next(arg.removeprefix('CHECK=') for arg in sys.argv
                          if arg.startswith('CHECK=')))
subprocess.run([*command, os.path.join(os.environ['TMPDIR'], 'tmp.temporary')], check=True)
print('  CHECK core/../core/sample.c')
subprocess.run([*command, '-DUSER', 'src/core/sample.c'], check=True)
""")
        expected = [arg for path in self.headers for arg in ("-include", str(self.root / path))]
        for tool in ("sparse", "smatch"):
            result = subprocess.run([KIT / "osa-k", "run", tool],
                                    env=dict(self.env, TMPDIR=str(self.source.parent)), cwd=self.root,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            directory, = (self.root / ".osa-k/reports").glob(f"run-*/reports/{tool}")
            policy = json.loads((directory / "policy.json").read_text())
            self.assertEqual(policy["native_files_sha256"], {
                path: hashlib.sha256((self.root / path).read_bytes()).hexdigest() for path in self.headers
            })
            self.assertEqual([item["path"] for item in policy["tool_setup"]["checker_includes"]],
                             self.headers)
            self.assertEqual(policy["tool_setup"]["models"], [])
            records, = (directory / "artifacts").glob(f"{tool}-checks-*")
            source, = records.glob("step-*/*.json")
            args = json.loads(source.read_text())["arguments"]
            self.assertEqual(args[-7:], ["-DUSER", *expected, "-fmax-warnings=unlimited", "src/core/sample.c"])
            probes = list(records.rglob("probe/*.json"))
            self.assertEqual(len(probes), 2)
            for path in probes:
                for option in ("-include", "-fmax-warnings=unlimited"):
                    self.assertNotIn(option, json.loads(path.read_text())["arguments"])

    def test_edit_during_last_checker_invalidates_an_otherwise_clean_pass(self):
        self.executable(self.bin / "sparse", """
import sys
from pathlib import Path
Path(sys.argv[sys.argv.index('-include') + 1]).write_text('changed')
""")
        result = self.run_driver("sparse")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("models changed after planning", result.stdout)

    def test_checker_matches_each_native_input_even_for_a_single_file_request(self):
        manifest = self.isolated_settings() / "project.json"
        data = json.loads(manifest.read_text())
        headers = data["checker_includes"]
        headers[0]["source_dirs"] = ["src/lib", "src/lib/nested", "src/vendor"]
        headers.append({"path": "src/vendor/absent.h", "reason": "Optional library.",
                        "source_dirs": ["src/vendor/lib"]})
        manifest.write_text(json.dumps(data))
        steps = ["core/sample.c", "core/../lib/nested/part.c", "library/other.c", "vendor/lib/skip.c"]
        for step in steps[1:]:
            path = self.root / "src" / step
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("int value;\n")
        for tool in ("sparse", "smatch"):
            result = subprocess.run([KIT / "osa-k", "run", tool, "src/core/sample.c"],
                                    env=dict(self.env, FIXTURE_STEPS=json.dumps(steps)),
                                    cwd=self.root, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            directory, = (self.root / ".osa-k/reports").glob(f"run-*/reports/{tool}")
            policy = json.loads((directory / "policy.json").read_text())
            self.assertEqual(set(policy["native_files_sha256"]), set(self.headers))
            self.assertEqual(policy["tool_setup"]["checker_includes"][-1]["active_source_dirs"], [])
            calls = {}
            for record in (directory / "artifacts").glob(f"{tool}-checks-*/step-*/check-*.json"):
                args = json.loads(record.read_text())["arguments"]
                calls[args[-1]] = [args[i + 1] for i, option in enumerate(args) if option == "-include"]
            first, second = [str(self.root / name) for name in self.headers]
            self.assertEqual(calls, dict(zip(steps, [[second], [first, second], [second], []], strict=True)))
