"""Verify that the native location and the calling context agree."""

import json
from pathlib import Path
import subprocess
import tempfile

from jsonschema import Draft202012Validator

from osa_k.reporting.invocation import read_invocation
from tests.fixtures.project import KIT
from tests.fixtures.managed import validate_report
from .fixture import SparseSmatchRunnerCase


class ExceptionsTest(SparseSmatchRunnerCase):
    def test_external_header_requires_a_matching_forced_kconfig(self):
        tree = tempfile.TemporaryDirectory()
        self.addCleanup(tree.cleanup)
        header = Path(tree.name) / "include/linux/kconfig.h"
        header.parent.mkdir(parents=True)
        header.touch()
        self.executable(self.bin / "make", f"""
import shlex, subprocess, sys
command = shlex.split(next(arg.removeprefix('CHECK=') for arg in sys.argv if arg.startswith('CHECK=')))
print("  CHECK core/sample.c")
subprocess.run([*command, "-include", "{header}", "src/core/sample.c"], check=True)
""")
        for tool in ("sparse", "smatch"):
            policy = self.isolated_settings() / tool / "config.json"
            data = json.loads(policy.read_text())
            data["kernel_exceptions"] = [dict(header="include/linux/types.h", message="reviewed", reason="ABI.")]
            data["kernel_exceptions"].append(dict(header="include/linux/fs.h", message="unused", reason="ABI."))
            diagnostics = [f"{header.parent}/types.h:3: warning: reviewed",
                           f"{self.root}/include/linux/types.h:3: warning: reviewed",
                           f"{header.parent}/types.h:3: warning: reviewed again"]
            expected = [True, False, False]
            if tool == "smatch":
                data["source_exceptions"] = [dict(file="src/core/sample.c", function=name,
                                                  message="reviewed", reason="Local invariant.")
                                             for name in ("square", "unused")]
                diagnostics += ["src/core/sample.c:2 square() warn: reviewed",
                                "src/core/sample.c:2 other() warn: reviewed"]
                expected += [True, False]
            policy.write_text(json.dumps(data))
            run = self.root / tool
            result = subprocess.run([KIT / "osa-k", "run", tool, "--audit", "--run-dir", run],
                                    env=dict(self.env, FIXTURE_DIAGNOSTIC="\n".join(diagnostics)),
                                    cwd=self.root, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            _, reports, _ = read_invocation(run)
            validate_report(run / "reports" / tool)
            evidence = reports[tool][2]
            audit = json.loads((run / "reports" / tool / "audit.json").read_bytes())
            self.assertEqual({row["state"] for row in audit["declarations"]}, {"applied", "partial"})
            for name, document in (("audit", audit), ("findings", evidence)):
                schema = json.loads((KIT / "schemas" / f"{name}.schema.json").read_bytes())
                validator = Draft202012Validator(schema)
                self.assertFalse(validator.is_valid(dict(document, analyzer="cppcheck")))
            findings = evidence["findings"]
            self.assertEqual([row["suppressed"] for row in findings], expected)
