"""Check public records across project, driver and process boundaries."""

import hashlib
import json
import os
import subprocess
import sys

from jsonschema import Draft202012Validator

from tests.fixtures.managed import ManagedProject, reindex
from tests.fixtures.project import KIT
from tests.requirements import requires_cppcheck


class ManagedResults(ManagedProject):
    def setUp(self):
        super().setUp()
        self.schema = Draft202012Validator(json.loads((KIT / "schemas/run.schema.json").read_text()))
        self.seen = set()

    def result(self, tool, outcome, status, *args):
        output = self.invoke(tool, *args, status=status)
        self.assertIn(f"Outcome: {outcome} (exit {status})", output)
        path, = set(self.logs.glob(f"reports/run-*/reports/{tool}/run.json")) - self.seen
        self.seen.add(path)
        record = json.loads(path.read_text())
        self.schema.validate(record)
        self.assertEqual((record["analyzer"], record["outcome"], record["status"]),
                         (tool, outcome, status))
        self.assertTrue(path.with_name("summary.log").read_text())
        self.assertNotIn("artifacts", record)
        return record

    def test_unsupported_cppcheck_cannot_start_analysis(self):
        self.executable("cppcheck", """
            import sys
            from pathlib import Path
            if sys.argv[1:] != ["--version"]:
                Path("analyzed").touch()
            print("Cppcheck 2.17.1")
        """)
        result = self.result("cppcheck", "incomplete", 2, "--compile-commands", self.database)
        self.assertIn("Cppcheck 2.22 or newer", result["failures"][0]["message"])
        self.assertFalse((self.root / "analyzed").exists())
        self.assertIsNone(result["coverage"])

    def test_cppcheck_uses_the_probed_binary_after_changing_directory(self):
        for folder in ("ci/bin", "bin"):
            (self.root / folder).mkdir(parents=True)
        self.executable("bin/cppcheck", """
            from pathlib import Path
            Path(__file__).with_suffix(".called").touch()
            print("Cppcheck 2.21")
        """)
        self.executable("ci/bin/cppcheck", """
            import sys
            from pathlib import Path
            with Path(__file__).with_suffix(".log").open("a") as log:
                print(sys.argv[1] if len(sys.argv) == 2 else "analysis", file=log)
            if "--version" in sys.argv:
                print("Cppcheck 2.22.0")
            elif "--errorlist" in sys.argv:
                print('<results><errors><error id="uninitvar"/></errors></results>')
            else:
                assert any(arg.startswith("--project=") for arg in sys.argv)
                report = next(arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--checkers-report="))
                Path(report).write_text("No critical errors encountered.\\nYes  Fixture::check")
                print("Checking src/unit.c ...")
                print('<results version="2"><cppcheck version="2.22"/><errors><error id="checkersReport" '
                      'severity="information" msg="Active checkers: 1/2"/></errors></results>', file=sys.stderr)
        """)
        (self.root / "src/unit.c").write_text(
            "/* cppcheck-suppress uninitvar ; Test the diagnostic catalogue. */\nint main(void) { return 0; }\n")
        env = dict(self.env, PATH="bin" + os.pathsep + os.environ["PATH"])
        proc = subprocess.run([sys.executable, "-B", KIT / "osa-k", "run", "cppcheck", "--root", self.root,
                               "--config-dir", "settings", "--compile-commands", self.database],
                              cwd=self.root / "ci", env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        path, = self.logs.glob("reports/run-*/reports/cppcheck/run.json")
        record = json.loads(path.read_bytes())
        binary = self.root / "ci/bin/cppcheck"
        self.assertEqual(record["tool"]["binary"], str(binary))
        self.assertEqual(record["tool"]["sha256"], hashlib.sha256(binary.read_bytes()).hexdigest())
        self.assertEqual(binary.with_suffix(".log").read_text().splitlines(), ["--version", "--errorlist", "analysis"])
        self.assertFalse((self.root / "bin/cppcheck.called").exists())

    def test_native_exit_requires_a_reason_and_preserves_the_batch(self):
        self.executable("cppcheck", """
            import sys
            from pathlib import Path
            if "--version" in sys.argv:
                print("Cppcheck 2.22.0")
                sys.exit(0)
            report = next(arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--checkers-report="))
            Path(report).write_text("No critical errors encountered.\\nYes  Fixture::check")
            print("Checking src/unit.c ...")
            print('<results version="2"><cppcheck version="2.22"/><errors><error id="checkersReport" '
                  'severity="information" msg="Active checkers: 1/2"/></errors></results>', file=sys.stderr)
            sys.exit(3)
        """)
        result = self.result("cppcheck", "incomplete", 2, "--compile-commands", self.database)
        issue, = result["failures"]
        self.assertEqual((issue["code"], issue["native_status"], issue["batch"]), ("unexplained_exit", 3, 1))
        self.assertEqual(issue["profile"], "module")
        self.assertTrue((next(iter(self.seen)).parent / issue["log"]).is_file())
        self.assertEqual(result["coverage"]["failed"], 1)
        self.assertEqual(result["timing"]["batches"][0]["batch"], 1)
        path, = self.seen
        issue["batch"] = 0
        path.write_text(json.dumps(result))
        reindex(path.parent)
        response = subprocess.run([sys.executable, KIT / "osa-k", "report", "verify", "--run", path.parents[2],
                                   "--format", "json"], capture_output=True, timeout=15)
        self.assertEqual(response.returncode, 2)
        error = json.loads(response.stdout)
        schema = json.loads((KIT / "schemas/report-verification-error.schema.json").read_bytes())
        Draft202012Validator(schema).validate(error)
        self.assertEqual(error["state"], "invalid")

    def test_incomplete_check_retains_findings_and_never_looks_clean(self):
        self.env["CHECKPATCH_PATH"] = str(self.root)
        warning = ("WARNING:SPACING: fixture\n#1: FILE: src/unit.c:1:\n+int  x;\n\n"
                   "total: 0 errors, 1 warnings, 0 checks, 1 lines checked\nsrc/unit.c has no obvious style problems and is ready for submission.")
        for native, status, outcome in ((1, 1, "findings"), (7, 2, "incomplete")):
            with self.subTest(native=native):
                self.executable("checkpatch.pl", f"import sys\nprint({warning!r})\nsys.exit({native})")
                result = self.result("checkpatch", outcome, status)
                self.assertEqual(result["findings"], 1)
                self.assertEqual(result["driver_status"], native)
                self.assertTrue(all((p.parent / "artifacts/checkpatch.out").exists() for p in self.seen))
        partial = warning.replace("1 warnings", "2 warnings")
        self.executable("checkpatch.pl", f"import sys\nprint({partial!r})\nsys.exit(1)")
        result = self.result("checkpatch", "incomplete", 2)
        self.assertIn("disagree", result["failures"][0]["message"])
        self.assertEqual(result["findings"], 1)
        self.result("checkpatch", "skipped", 0, "src/vendor/ignored.c")

    @requires_cppcheck("clang", "clang-tidy", "cc")
    def test_bad_database_and_failed_export_cannot_fall_back_to_source_analysis(self):
        settings = self.root / "settings"
        script = settings / "project_ops.py"
        script.write_text("raise RuntimeError('fixture export failed')")
        self.database.write_text("invalid json")
        for tool in ("csa", "clang-tidy", "cppcheck"):
            with self.subTest(tool=tool):
                bad = self.result(tool, "incomplete", 2, "--compile-commands", self.database)
                self.assertNotIn("command exited", str(bad["failures"]))
                failed = self.result(tool, "incomplete", 2)
                self.assertIn("command exited", str(failed["failures"]))
