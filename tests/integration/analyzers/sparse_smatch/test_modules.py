"""Reconcile parallel checker calls separately for each external module."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

from osa_k.analyzers.sparse_smatch.coverage import verify_steps
from osa_k.reporting.invocation import read_invocation
from osa_k.reporting.snapshot import load
from tests.fixtures.project import KIT
from .fixture import SparseSmatchRunnerCase


class ModulesTest(SparseSmatchRunnerCase):
    def setUp(self):
        super().setUp()
        manifest = self.isolated_settings() / "project.json"
        project = json.loads(manifest.read_text())
        project["modules"] = ["src/core", "src/bus"]
        project["ops"]["commands"]["kbuild_check"]["command"] = ["make", "{module}", "{checker}"]
        manifest.write_text(json.dumps(project))
        other = self.root / "src/bus/sample.c"
        other.parent.mkdir()
        other.write_text("int bus;\n")
        self.commit_source("build a second module")
        self.executable(self.bin / "make", """
import os, subprocess, sys
from pathlib import Path
module = Path(sys.argv[1])
if module.name == os.environ.get("STOP"):
    sys.exit(1)
if module.name == os.environ.get("FIXTURE_ALIAS_MODULE"):
    (module.parent / "alias.c").symlink_to(module / "sample.c")
print("  CHECK   sample.c", flush=True)
if module.name != os.environ.get("OMIT"):
    subprocess.run([*sys.argv[2:], "sample.c"], cwd=module, check=True)
""")

    def test_shared_source_requires_independent_evidence_in_both_steps(self):
        shared = self.root / "src/shared.c"
        shared.write_text("int shared;\n")
        self.git("add", "src/shared.c")
        self.executable(self.bin / "make", """
import subprocess, sys
from pathlib import Path
module = Path(sys.argv[1])
print("  CHECK   ../shared.c", flush=True)
subprocess.run([*sys.argv[2:], "../shared.c"], cwd=module, check=True)
""")
        run = self.root / "run"
        result = subprocess.run([KIT / "osa-k", "run", "sparse", "src/shared.c", "--run-dir", run],
                                cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        moved = run.rename(self.root / "moved")
        shared.unlink()
        _, reports, _ = read_invocation(moved)
        _, sources, _, policy = reports["sparse"]
        self.assertEqual(sources["completed"], ["src/shared.c"])
        self.assertEqual(sources["coverage"]["completed"], 2)
        first, second = sources["kbuild"]
        first["calls"].append(second["calls"].pop())
        with self.assertRaisesRegex(ValueError, "checker evidence"):
            verify_steps(sources, policy)
        second["calls"].append(first["calls"].pop())
        for path in ("userspace/reader/main.c", "src/sample.mod.c", "../outside.c"):
            first["announced"] = [path]
            first["calls"][0]["file"] = path
            with self.assertRaises(ValueError):
                verify_steps(sources, policy)

    def test_smatch_probe_and_worker_share_project_data_across_callers(self):
        env = self.env.copy()
        del env["SMATCH_DATA_DIR"]
        model = "kernel.unreachable.turn_off"
        for directory in (self.root, self.root / "src", self.root / "src/bus"):
            data = directory / "smatch_data"
            data.mkdir()
            (data / model).write_text(directory.name)
        for cwd in (self.root / "src", self.root / "src/bus"):
            with self.subTest(cwd=cwd):
                cli = KIT / "osa-k"
                args = ["--root", self.root]
                probe = subprocess.run([cli, "project", "probe", "--analyzer", "smatch", "--format", "json", *args],
                                       cwd=cwd, env=env, text=True, capture_output=True, timeout=30)
                self.assertEqual(probe.returncode, 0, probe.stdout + probe.stderr)
                resources = json.loads(probe.stdout)["analyzers"]["smatch"]["resources"]
                self.assertEqual(resources["smatch_data"], str(self.root / "smatch_data"))
                run = self.root / f"report-{cwd.name}"
                result = subprocess.run([cli, "run", "smatch", *args, "--run-dir", run],
                                        cwd=cwd, env=env, text=True, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                _, reports, _ = read_invocation(run)
                hashes = reports["smatch"][1]["input_sha256"]
                self.assertEqual(hashes[f"model/{model}"], hashlib.sha256(self.root.name.encode()).hexdigest())

    def test_module_local_paths_survive_offline_verification(self):
        run = self.root / "run"
        result = subprocess.run([KIT / "osa-k", "run", "sparse", "--run-dir", run],
                                cwd=self.root, env=dict(self.env, FIXTURE_DIAGNOSTIC="sample.c:4: warning: test"),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        _, reports, _ = read_invocation(run)
        _, sources, findings, policy = reports["sparse"]
        files = ["src/bus/sample.c", "src/core/sample.c"]
        self.assertEqual(sources["completed"], files)
        self.assertEqual(sorted(row["file"] for row in findings["findings"]), files)
        first, second = sources["kbuild"]
        self.assertEqual(Path(first["calls"][0]["directory"]), self.root / "src/core")
        second["calls"] = first["calls"]
        with self.assertRaisesRegex(ValueError, "checker evidence"):
            verify_steps(sources, policy)

    def test_two_modules_and_userspace_share_a_single_invocation(self):
        if not shutil.which("clang"):
            self.skipTest("clang not found")
        reader = self.root / "userspace/reader/main.c"
        reader.write_text("int main(void) { return 0; }\n")
        manifest = self.isolated_settings() / "project.json"
        project = json.loads(manifest.read_text())
        project["analyzers"] = ["sparse", "csa"]
        for config in manifest.parent.glob("*/config.json"):
            if config.parent.name not in project["analyzers"]:
                config.unlink()
        manifest.write_text(json.dumps(project))
        self.git("add", "userspace", "scripts")
        self.git("commit", "-qm", "select one userspace source")
        run = self.root / "report"
        result = subprocess.run([KIT / "osa-k", "run", "all", "--run-dir", run, "--require-coverage"],
                                cwd=self.root, env=dict(self.env, PATH=f"{self.bin}:{os.environ['PATH']}"),
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        _, reports, _ = read_invocation(run)
        files = ["src/bus/sample.c", "src/core/sample.c"]
        self.assertEqual(reports["sparse"][1]["completed"], files)
        self.assertEqual(reports["csa"][1]["completed"], [*files, "userspace/reader/main.c"])
        self.assertIsNone(reports["csa"][2])
        self.assertIsNone(reports["sparse"][2])
        _, selected, _ = read_invocation(run, findings_for="csa")
        self.assertIsNone(selected["sparse"][2])
        self.assertIn("findings", selected["csa"][2])

    def test_one_module_cannot_hide_a_lost_checker_in_another(self):
        schema = json.loads((KIT / "schemas/sources.schema.json").read_bytes())
        for failure in ("OMIT", "STOP"):
            run = self.root / failure
            result = subprocess.run([KIT / "osa-k", "run", "sparse", "--run-dir", run],
                                    cwd=self.root, env={**self.env, failure: "bus"},
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            if failure == "OMIT":
                self.assertIn("src/bus: Missing checker record", result.stdout)
            directory = run / "reports/sparse"
            data = json.loads((directory / "sources.json").read_bytes())
            Draft202012Validator(schema).validate(data)
            step = data["kbuild"][1]
            self.assertEqual(bool(step["announced"]), failure == "OMIT")
            self.assertEqual(step["calls"], [])
            with self.assertRaises(ValueError):
                verify_steps(data, json.loads((directory / "policy.json").read_bytes()))

    def test_kbuild_checks_required_kernel_sources_only_in_full_runs(self):
        (self.root / "src/alias.c").symlink_to("core/sample.c")
        manifest = self.isolated_settings() / "project.json"
        project = json.loads(manifest.read_bytes())
        project["ops"]["commands"]["build_context"] = {
            "command": [sys.executable, "context.py"], "required_source_targets": ["driver", "programs"]}
        manifest.write_text(json.dumps(project))
        for index, (paths, args, expected) in enumerate((
            ([], [], 0),
            (["src/core/sample.c"], [], 0),
            (["src/alias.c"], [], 0),
            (["src/core/missing.c"], [], 2),
            (["src/core/missing.c"], ["src/core/sample.c"], 0),
        )):
            context = dict(environment={}, metadata={},
                           required_sources={"driver": paths, "programs": ["userspace/reader/main.c"]})
            (self.root / "context.py").write_text(f"print({json.dumps(context)!r})\n")
            run = self.root / f"required-{index}"
            result = subprocess.run([KIT / "osa-k", "run", "sparse", *args, "--run-dir", run],
                                    cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
            if expected:
                self.assertIn("Missing required sources for driver: src/core/missing.c", result.stdout)
            else:
                read_invocation(run)

    def test_duplicate_created_by_kbuild_preserves_driver_results(self):
        manifest = self.isolated_settings() / "project.json"
        project = json.loads(manifest.read_bytes())
        project["ops"]["commands"]["build_context"] = {
            "command": [sys.executable, "context.py"], "required_source_targets": ["driver"]}
        manifest.write_text(json.dumps(project))
        context = dict(environment={}, metadata={}, required_sources={"driver": ["src/core/sample.c", "src/alias.c"]})
        (self.root / "context.py").write_text(f"print({json.dumps(context)!r})\n")
        env = dict(self.env, FIXTURE_ALIAS_MODULE="core", FIXTURE_DIAGNOSTIC="sample.c:4: warning: test")
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                run = self.root / f"duplicate-{tool}"
                result = subprocess.run([KIT / "osa-k", "run", tool, "--run-dir", run], cwd=self.root,
                                        env=env, capture_output=True, text=True, timeout=30)
                (self.root / "src/alias.c").unlink()
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                directory = run / "reports" / tool
                record = json.loads((directory / "run.json").read_bytes())
                self.assertEqual((record["outcome"], record["status"]), ("incomplete", 2))
                self.assertIn("Duplicate required source for driver", record["failures"][0]["message"])
                self.assertEqual((record["driver_status"], record["findings"]), (1, 2))
                self.assertEqual((record["coverage"]["selected"], record["coverage"]["completed"]), (2, 2))
                self.assertIn("kbuild_check", record["timing"])
                evidence = load(directory, "findings.json.zst", record["evidence_sha256"])
                self.assertEqual(evidence["counts"]["active"], 2)
                self.assertIn("Duplicate required source", (directory / "summary.log").read_text())

    def test_completed_inputs_must_cover_required_groups_only_on_full_scans(self):
        path = self.isolated_settings() / "sparse/config.json"
        config = json.loads(path.read_text())
        manifest = path.parents[1] / "project.json"
        project = json.loads(manifest.read_bytes())
        project["source_groups"] = {"core": ["src/core/**"], "tests": ["**/kunit/*.c"]}
        project["coverage_sets"] = {"module": ["core", "tests"]}
        manifest.write_text(json.dumps(project))
        config["coverage_set"] = "module"
        path.write_text(json.dumps(config))
        for args, status in [((), 2), (("src/core/sample.c",), 0)]:
            run = self.root / f"report-{status}"
            result = subprocess.run([KIT / "osa-k", "run", "sparse", *args, "--run-dir", run],
                                    cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, status, result.stdout + result.stderr)
            if status:
                self.assertIn("Required coverage missing: tests", result.stdout)
            else:
                read_invocation(run)
