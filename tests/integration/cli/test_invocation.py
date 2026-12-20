"""Verify the public invocation as a portable unit, including its identity."""

import concurrent.futures
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from jsonschema import Draft202012Validator

from tests.fixtures.managed import ManagedProject, reindex
from tests.fixtures.project import KIT


class InvocationTest(ManagedProject):
    def setUp(self):
        super().setUp()
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env["CHECKPATCH_PATH"] = str(self.root)
        self.executable("checkpatch.pl", """
            print("total: 0 errors, 0 warnings, 0 checks, 1 lines checked")
            print("src/unit.c has no obvious style problems and is ready for submission.")
        """)
        self.first = self.work / "first"
        self.second = self.work / "second"

    def verify(self, path, *extra, status=0):
        proc = subprocess.run([sys.executable, "-B", KIT / "osa-k", "report", "verify", "--run", path,
                               "--format", "json", *extra], cwd=self.work, text=True, timeout=30,
                              capture_output=True, env={"PATH": ""})
        self.assertEqual(proc.returncode, status, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        if status == 2:
            schema = json.loads((KIT / "schemas/report-verification-error.schema.json").read_text())
            Draft202012Validator(schema).validate(json.loads(proc.stdout))
            return proc.stderr
        return json.loads(proc.stdout)

    @unittest.skipUnless(shutil.which("clang"), "Clang absent")
    def test_an_unbound_database_cannot_prove_a_full_scan(self):
        self.invoke("csa", "--run-dir", self.first, "--compile-commands", self.database)
        self.verify(self.first, "--require-coverage")
        self.assertIn("--compile-manifest", self.verify(self.first, "--require-full", status=2))
        self.invoke("csa", "--run-dir", self.second)
        self.verify(self.second, "--require-full", "--require-coverage")

    def test_leading_dash_in_a_project_path_is_not_an_option(self):
        manifest = self.root / "settings/project.json"
        project = json.loads(manifest.read_bytes())
        project["scopes"]["sources"] = ["."]
        manifest.write_text(json.dumps(project))
        source = self.root / "-unit.c"
        source.write_text("int value;\n")
        self.executable("checkpatch.pl", """
            import sys
            from pathlib import Path
            if "--version" not in sys.argv:
                path = Path(__file__).parent / "-unit.c"
                assert str(path) in sys.argv
                print("total: 0 errors, 0 warnings, 0 checks, 1 lines checked")
                print(f"{path} has no obvious style problems and is ready for submission.")
        """)
        for path, run in (("./-unit.c", self.first), (source, self.second)):
            with self.subTest(path=path):
                self.invoke("checkpatch", path, "--run-dir", run, "--require-coverage")
                self.verify(run, "--require-coverage")
                data = json.loads((run / "reports/checkpatch/sources.json").read_bytes())
                self.assertEqual(data["completed"], [source.name])
        self.invoke("checkpatch", "-unit.c", status=2)

    def test_reports_do_not_create_missing_active_roots(self):
        path = self.root / "settings/project.json"
        project = json.loads(path.read_text())
        project["scopes"]["sources"].extend(["missing", "lib"])
        path.write_text(json.dumps(project))
        destination = self.root / "lib/reports/attempt"
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                error = self.invoke("checkpatch", "--require-coverage", "--run-dir", destination, status=2)
                self.assertIn("lib", error)
                self.assertFalse((self.root / "lib").exists())
        self.invoke("checkpatch", "../outside.c", "--run-dir", destination, status=2)
        self.assertFalse((self.root / "lib").exists())
        self.invoke("checkpatch", "--run-dir", self.root / "lib/../attempt", status=2)
        self.assertFalse((self.root / "lib").exists())
        self.invoke("checkpatch", "--run-dir", self.first, status=2)
        run = json.loads((self.first / "reports/checkpatch/run.json").read_bytes())
        self.assertEqual(run["outcome"], "incomplete")
        self.assertIn("lib", run["failures"][0]["message"])

    def source_checks(self, scope):
        settings = self.root / "settings"
        path = settings / "project.json"
        project = json.loads(path.read_text())
        selected = ["checkpatch", "coccicheck"]
        for tool in set(project["analyzers"]) - set(selected):
            shutil.rmtree(settings / tool)
        project["analyzers"] = selected
        config = settings / "coccicheck/config.json"
        config.write_text(json.dumps(dict(json.loads(config.read_text()), scope=scope)))
        return path, project

    def test_reports_protect_the_roots_of_unselected_checks(self):
        path, project = self.source_checks("module")
        project["scopes"]["module"] = ["lib"]
        path.write_text(json.dumps(project))
        error = self.invoke("checkpatch", "--run-dir", self.root / "lib/reports/attempt", status=2)
        self.assertIn("would create a missing source root", error)
        self.assertFalse((self.root / "lib").exists())
        self.invoke("checkpatch", "--require-coverage", "--run-dir", self.first)
        self.assertFalse((self.root / "lib").exists())
        self.invoke("coccicheck", "--run-dir", self.second, status=2)
        run = json.loads((self.second / "reports/coccicheck/run.json").read_bytes())
        self.assertIn("lib", run["failures"][0]["message"])

    def test_invalid_scope_does_not_protect_excluded_roots(self):
        path, project = self.source_checks("typo")
        project["scopes"]["sources"].append("out")
        project["exclude_directories"].append(dict(path="out", reason="Generated files", unless_env="WITH_OUT=1"))
        path.write_text(json.dumps(project))
        output = self.root / "out/reports/attempt"
        self.env["WITH_OUT"] = "1"
        self.invoke("all", "--run-dir", output, status=2)
        self.assertFalse((self.root / "out").exists())
        del self.env["WITH_OUT"]
        self.check_partial_result(output, "invalid scope 'typo'")

    def test_missing_sibling_only_blocks_its_own_analyzer(self):
        path, project = self.source_checks("module")
        project["scopes"]["module"] = ["out/generated"]
        path.write_text(json.dumps(project))
        output = self.root / "out"
        self.check_partial_result(output, "out/generated")
        self.assertFalse((output / "generated").exists())

    def check_partial_result(self, output, message):
        self.invoke("all", "--run-dir", output, status=2)
        index = json.loads((output / "result.json").read_bytes())
        self.assertEqual(index["status"], 2)
        self.assertEqual({row["analyzer"]: row["outcome"] for row in index["reports"]},
                         {"checkpatch": "clean", "coccicheck": "incomplete"})
        run = json.loads((output / "reports/coccicheck/run.json").read_bytes())
        self.assertIn(message, run["failures"][0]["message"])

    def test_invalid_exclusion_is_reported_without_creating_a_missing_root(self):
        path = self.root / "settings/project.json"
        project = json.loads(path.read_text())
        project["scopes"]["sources"].append("lib")
        path.write_text(json.dumps(project))
        self.env["SAMPLE_EXCLUDE_DIRS"] = str(self.root / "src/*/../core")
        self.invoke("checkpatch", "--run-dir", self.root / "lib/report", status=2)
        self.assertFalse((self.root / "lib").exists())
        self.invoke("checkpatch", "--run-dir", self.first, status=2)
        run = json.loads((self.first / "reports/checkpatch/run.json").read_bytes())
        self.assertIn("expected a literal directory", run["failures"][0]["message"])

    def test_missing_source_in_report_layout_is_protected(self):
        path = self.root / "settings/project.json"
        project = json.loads(path.read_text())
        for name in ("reports", "reports/checkpatch", "reports/checkpatch/artifacts"):
            with self.subTest(name=name):
                project["scopes"]["sources"] = ["src", "out/" + name]
                path.write_text(json.dumps(project))
                self.invoke("checkpatch", "--run-dir", self.root / "out", status=2)
                self.assertFalse((self.root / "out").exists())

    def test_isolated_writers_and_offline_transfer(self):
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda p: self.invoke("checkpatch", "--run-dir", p), (self.first, self.second)))
        self.assertFalse(self.logs.exists())
        self.invoke("checkpatch", "--run-dir", self.first, status=2)
        moved = self.work / "archive"
        shutil.copytree(self.first, moved)
        shutil.rmtree(self.first)
        shutil.rmtree(self.root)
        record = self.verify(moved, "--analyzer", "checkpatch", "--expect-status", "0", "--require-full")
        self.assertNotEqual(record["index"]["invocation_id"], self.verify(self.second)["index"]["invocation_id"])
        self.assertEqual(record["runs"]["checkpatch"]["status"], 0)
        self.assertIsNone(record["compilation"])
        self.verify(moved, "--expect-build", "CC=cc", status=2)
        for option, value in (("--expect-status", "1"), ("--kit-commit", "0" * 40), ("--commit", "0" * 40),
                              ("--analyzer", "all"), ("--project", "another"), ("--expect-database", "a")):
            self.verify(moved, option, value, status=2)

    def test_index_integrity_and_cross_run_substitution(self):
        self.invoke("checkpatch", "--run-dir", self.first)
        self.invoke("checkpatch", "--run-dir", self.second)
        index = self.first / "result.json"
        saved = index.read_bytes()
        original = json.loads(saved)
        row, = original["reports"]
        for change in ({"schema_version": 99}, {"status": 1}, {"project": "another"}, {"unexpected": True},
                       {"analyzers": ["checkpatch"] * 2}, {"requested": "all"}, {"reports": []},
                       {"reports": [row, row]}, {"reports": [row | {"status": 1}]},
                       {"reports": [row | {"outcome": "skipped"}]},
                       {"reports": [row | {"directory": "../other"}]}):
            with self.subTest(change=change):
                index.write_text(json.dumps(original | change))
                self.verify(self.first, status=2)
        index.write_bytes(b'{"status":0,' + saved[1:])
        self.verify(self.first, status=2)
        index.write_bytes(saved)
        directory = self.first / row["directory"]
        shutil.rmtree(directory)
        self.verify(self.first, status=2)
        directory.symlink_to(self.second / row["directory"])
        self.verify(self.first, status=2)
        directory.unlink()
        shutil.copytree(self.second / row["directory"], directory)
        reindex(directory)
        self.assertIn("disagree", self.verify(self.first, status=2))

    def test_worker_failure_is_retained_and_refused(self):
        self.executable("checkpatch.pl", "raise SystemExit(7)")
        self.invoke("checkpatch", "--run-dir", self.first, status=2)
        self.assertTrue((self.first / "reports/checkpatch/execution.log").is_file())
        self.assertIn("Incomplete", self.verify(self.first, status=2))
