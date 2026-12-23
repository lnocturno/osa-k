"""Exercise the public checkout runner against an isolated synthetic test suite."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

from tests.fixtures.project import KIT


class CheckoutResults(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.checkout = self.work / "kit"
        self.checkout.mkdir()
        shutil.copy(KIT / "osa-k", self.checkout)
        shutil.copytree(KIT / "osa_k", self.checkout / "osa_k")
        tests = self.checkout / "tests"
        tests.mkdir()
        (tests / "__init__.py").touch()
        self.suite = tests / "test_example.py"
        self.schema = Draft202012Validator(json.loads((KIT / "schemas/self-test.schema.json").read_bytes()))

    def check(self, source, expected, state):
        self.suite.write_text(source)
        path = self.work / "result.json"
        path.unlink(missing_ok=True)
        args = [sys.executable, "-B", self.checkout / "osa-k", "self-test", "--result-file", path.name]
        result = subprocess.run(args, cwd=self.work, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, expected, result.stderr)
        record = json.loads(path.read_bytes())
        self.schema.validate(record)
        self.assertEqual((record["status"], record["state"]), (expected, state))
        return record

    def test_text_run_discovers_the_checkout_suite_from_another_directory(self):
        self.suite.write_text("import unittest\nclass Fixture(unittest.TestCase):\n"
                              "    def test_probe(self): self.fail('fixture failure')\n")
        result = subprocess.run([self.checkout / "osa-k", "self-test"], cwd=self.work,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("fixture failure", result.stderr)

    @unittest.skipUnless(shutil.which("make"), "Make is not installed")
    def test_make_test_accepts_a_result_file_starting_with_a_dash(self):
        shutil.copy(KIT / "Makefile", self.checkout)
        self.suite.write_text("import unittest\nclass Fixture(unittest.TestCase):\n    def test_ok(self): pass\n")
        result = subprocess.run(["make", "test", "RESULT_FILE=-results.json"], cwd=self.checkout,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        record = json.loads((self.checkout / "-results.json").read_bytes())
        self.schema.validate(record)
        self.assertEqual((record["state"], record["tests"]), ("passed", 1))

    def test_probe_requires_cpp_and_version_sort(self):
        from tests.requirements import probe

        which = shutil.which
        for missing in ("cpp", "sort"):
            with patch("tests.requirements.shutil.which",
                       side_effect=lambda name, missing=missing: None if name == missing else which(name)):
                result = probe()
            self.assertEqual(result["state"], "incomplete")
            self.assertIn(f"Unavailable: {missing}", result["errors"])

    def cppcheck(self, directory, version):
        tool = directory / "cppcheck"
        tool.write_text(f"#!/bin/sh\necho 'Cppcheck {version}'\n")
        tool.chmod(0o755)
        return tool

    def test_relative_path_survives_discovery_and_fixture_directories(self):
        shutil.copy(KIT / "tests/requirements.py", self.checkout / "tests")
        integration = self.checkout / "tests/integration"
        integration.mkdir()
        shutil.copy(KIT / "tests/integration/__init__.py", integration)
        self.suite = integration / self.suite.name
        (self.work / "bin").mkdir()
        selected = self.cppcheck(self.work / "bin", "2.22.0")
        self.cppcheck(self.checkout, "2.21.0")
        path = os.pathsep.join(("bin", str(self.checkout), os.environ["PATH"]))
        with patch.dict(os.environ, PATH=path):
            probe = subprocess.run([sys.executable, "-B", self.checkout / "osa-k", "self-test",
                                    "--probe", "--format", "json"], cwd=self.work, capture_output=True, timeout=15)
            self.assertIn(probe.returncode, (0, 2), probe.stderr)
            self.assertEqual(json.loads(probe.stdout)["resources"]["cppcheck"], str(selected))
            self.check("""
from pathlib import Path
import subprocess
import unittest
from tests.requirements import requires_cppcheck

class Fixture(unittest.TestCase):
    @requires_cppcheck()
    def test_tool(self):
        output = subprocess.check_output(["cppcheck", "--version"], cwd="tests", text=True)
        self.assertEqual(output.strip(), "Cppcheck 2.22.0")
        Path("checked").touch()
""", 0, "passed")
        marker = self.checkout / "checked"
        marker.unlink()
        env = dict(os.environ, PATH=os.pathsep.join(("../bin", str(self.checkout), os.environ["PATH"])))
        result = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests/integration",
                                 "-t", "."], cwd=self.checkout, env=env, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(marker.exists(), result.stderr)

    def test_unrepresentable_path_stops_before_selecting_a_fallback(self):
        caller = self.work / "osa:ci"
        (caller / "bin").mkdir(parents=True)
        self.cppcheck(caller / "bin", "2.22.0")
        self.cppcheck(self.checkout, "2.21.0")
        shutil.copy(KIT / "tests/requirements.py", self.checkout / "tests")
        args = [sys.executable, "-B", self.checkout / "osa-k", "self-test"]
        env = dict(os.environ, PATH=os.pathsep.join(("bin", str(self.checkout), os.environ["PATH"])))
        probe = subprocess.run([*args, "--probe", "--format", "json"], cwd=caller, env=env,
                               capture_output=True, timeout=15)
        self.assertEqual(probe.returncode, 2, probe.stderr)
        record = json.loads(probe.stdout)
        self.assertEqual((record["state"], record["resources"]), ("incomplete", {}))
        self.assertIn("relative PATH", record["errors"][0])
        run = subprocess.run([*args, "--result-file", "result.json"], cwd=caller, env=env,
                             capture_output=True, timeout=15)
        self.assertEqual(run.returncode, 2, run.stderr)
        record = json.loads((caller / "result.json").read_bytes())
        self.schema.validate(record)
        self.assertEqual((record["state"], record["tests"]), ("incomplete", 0))
        self.assertIn("relative PATH", record["problems"][0]["reason"])

    def test_outdated_cppcheck_is_an_unmet_dependency(self):
        cppcheck = self.cppcheck(self.work, "2.21.0")
        env = dict(os.environ, PATH=str(self.work) + os.pathsep + os.environ["PATH"])
        result = subprocess.run([sys.executable, "-B", KIT / "osa-k", "self-test", "--probe", "--format", "json"],
                                cwd=self.work, env=env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 2, result.stderr)
        record = json.loads(result.stdout)
        self.assertEqual(record["state"], "incomplete")
        self.assertEqual(record["resources"]["cppcheck"], str(cppcheck))
        reason, = [error for error in record["errors"] if "Cppcheck 2.22 or newer" in error]
        from tests.requirements import requires_cppcheck

        with patch.dict(os.environ, PATH=env["PATH"]):
            case = requires_cppcheck()(lambda: None)
        with self.assertRaises(unittest.SkipTest) as skipped:
            case()
        self.assertEqual(str(skipped.exception), reason)

    def test_probe_requires_json_pp_in_the_selected_perl(self):
        perl = self.work / "perl"
        perl.write_text('#!/bin/sh\nif [ "$1" = "-MJSON::PP" ]; then exit 1; fi\n')
        perl.chmod(0o755)
        env = dict(os.environ, PATH=str(self.work) + os.pathsep + os.environ["PATH"])
        result = subprocess.run([sys.executable, "-B", KIT / "osa-k", "self-test", "--probe", "--format", "json"],
                                cwd=self.work, env=env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 2, result.stderr)
        record = json.loads(result.stdout)
        self.assertEqual(record["resources"]["perl"], str(perl))
        self.assertIn("Unavailable: Perl module JSON::PP", record["errors"])

    def test_noisy_sort_cannot_corrupt_probe_json(self):
        cppcheck = self.cppcheck(self.work, "2.22.0")
        sort = self.work / "sort"
        sort.write_text("#!/bin/sh\necho 'unsupported option'\nexit 1\n")
        sort.chmod(0o755)
        env = dict(os.environ, PATH=str(self.work) + os.pathsep + os.environ["PATH"])
        result = subprocess.run([sys.executable, "-B", KIT / "osa-k", "self-test", "--probe", "--format", "json"],
                                cwd=self.work, env=env, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 2, result.stderr)
        record = json.loads(result.stdout)
        self.assertEqual(record["state"], "incomplete")
        self.assertEqual(record["resources"]["cppcheck"], str(cppcheck))
        self.assertTrue(any("sort -CV" in error for error in record["errors"]))

    def test_missing_diff_skips_only_the_native_file_test(self):
        shutil.copy(KIT / "tests/requirements.py", self.checkout / "tests")
        for name in ("git", "perl"):
            (self.work / name).symlink_to(sys.executable)
        with patch.dict(os.environ, PATH=str(self.work)):
            result = self.check("""import unittest
from tests.requirements import requires_checkpatch

class Fixture(unittest.TestCase):
    @requires_checkpatch("diff")
    def test_native(self): self.fail("missing diff")
    def test_stub(self): pass
""", 2, "incomplete")
        self.assertEqual((result["tests"], result["skipped"], result["failures"]), (2, 1, 0))
        self.assertEqual(result["problems"][0]["reason"], "Unavailable: diff")

    def test_incomplete_discovery_skips_and_interruptions(self):
        prefix = "import unittest\nclass Case(unittest.TestCase):\n    def test_it(self): "
        self.assertEqual(self.check("", 2, "incomplete")["tests"], 0)
        self.assertEqual(self.check("raise RuntimeError('discovery')", 2, "incomplete")["errors"], 1)
        skipped = self.check(prefix + "self.skipTest('no tool')", 2, "incomplete")
        self.assertEqual(skipped["skipped"], 1)
        self.assertEqual(skipped["problems"][0]["reason"], "no tool")
        self.check(prefix + "raise KeyboardInterrupt", 130, "interrupted")
        self.check(prefix + "import os, signal; os.kill(os.getpid(), signal.SIGTERM)", 143, "interrupted")
        self.assertEqual(self.check(prefix + "self.fail('reason')", 1, "failed")["failures"], 1)
        passed = self.check(prefix + "print('extra output')", 0, "passed")
        self.assertEqual(passed["tests"], 1)
        path = self.work / "result.json"
        repeated = subprocess.run([self.checkout / "osa-k", "self-test", "--result-file", path],
                                  cwd=self.work, capture_output=True, timeout=15)
        self.assertEqual(repeated.returncode, 2)
        self.assertEqual(json.loads(path.read_bytes()), passed)

    def test_expected_and_unexpected_results_are_separate(self):
        record = self.check("""import unittest
class Case(unittest.TestCase):
    @unittest.expectedFailure
    def test_known(self): self.fail()
    @unittest.expectedFailure
    def test_fixed(self): pass
""", 1, "failed")
        self.assertEqual((record["expected_failures"], record["unexpected_successes"]), (1, 1))
        self.assertEqual(len(record["problems"]), 2)
