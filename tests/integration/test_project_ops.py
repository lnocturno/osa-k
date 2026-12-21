"""Contract checks with small Git projects independent of external checkouts."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from osa_k.execution.selection import Selection
from osa_k.execution import runner
from osa_k.execution.context import AnalysisContext
from osa_k.project import discover
from osa_k.policy import resolution as policy

from tests.fixtures.project import KIT, forbid_execution


class ProjectOpsTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="kit projects "))
        self.root = Path(folder).resolve() / "project"
        self.directory = self.root / "scripts/analyzers"
        self.manifest = self.directory / "project.json"
        self.script = self.directory / "project_ops.py"
        self.env = dict(PATH=f"{self.root}:{os.environ['PATH']}", HOME=folder,
                        GIT_CONFIG_NOSYSTEM="1")
        self.paths = dict(output=self.root / "commands.json", log=self.root / "build.log")

    def checkout(self, example="compiled"):
        shutil.copytree(KIT / "examples" / example, self.root)
        subprocess.run(["git", "init", "-q"], cwd=self.root, env=self.env, check=True)
        subprocess.run(["git", "add", "."], cwd=self.root, env=self.env, check=True)
        return json.loads(self.manifest.read_text())

    def cli(self, *args, status=0):
        proc = subprocess.run([sys.executable, "-B", KIT / "osa-k", *args, "--root", self.root],
                              cwd=self.root.parent, env=self.env, timeout=20,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.assertEqual(proc.returncode, status, proc.stdout)
        return proc.stdout

    @unittest.skipUnless(shutil.which("clang") and shutil.which("cc"), "Quick start requires Clang and cc")
    def test_quick_start_verifies_the_documented_csa_result(self):
        self.checkout("compiled")
        report = self.root / "report"
        self.cli("project", "validate", "--check-ops")
        self.cli("project", "probe", "--analyzer", "csa")
        self.cli("run", "csa", "--require-coverage", "--run-dir", report)
        verified = subprocess.run(
            [sys.executable, "-B", KIT / "osa-k", "report", "verify", "--run", report,
             "--project", "example-library", "--analyzer", "csa", "--require-full",
             "--require-coverage", "--format", "json"],
            cwd=self.root.parent, env=self.env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        run = json.loads(verified.stdout)["runs"]["csa"]
        self.assertEqual(run["outcome"], "clean")
        self.assertEqual(run["coverage"]["completed"], 1)
        section = (KIT / "README.md").read_text().split("## Quick start\n", 1)[1].split("\n## ", 1)[0]
        excerpt = json.loads(section.split("```json\n", 1)[1].split("```", 1)[0])
        self.assertEqual(excerpt, {key: run[key] for key in ("outcome", "status", "findings", "coverage")})

    def test_only_configured_tools_run_without_binding_or_project_code(self):
        self.checkout("source")
        self.assertIn("example-source", self.cli("project", "validate"))
        with self.assertRaisesRegex(ValueError, "does not implement"):
            discover(self.root).ops.compile_commands(scope="all", **self.paths)
        files = json.loads(self.cli("policy", "files", "--format", "json"))
        self.assertEqual({row["analyzer"]: row["selected_tracked_files"] for row in files},
                         {"checkpatch": ["src/limits.c"], "coccicheck": ["src/limits.c"]})
        self.assertIn("Expected project", self.cli("run", "all", "--project", "wrong", status=2))
        self.assertIn("no configuration", self.cli("run", "sparse", status=2))

    def test_kbuild_example_passes_the_checker_and_preserves_build_status(self):
        self.checkout("kbuild")
        self.cli("project", "validate", "--check-ops")
        project = discover(self.root)
        self.assertEqual(project.spec.tools, ("sparse", "smatch"))
        self.assertEqual(tuple(project.ops.commands), ("build_context", "kbuild_check"))
        kernel = self.root.parent
        (kernel / "Makefile").write_text(
            "modules:\n"
            "\t@echo M='$(M)' C=$(C) V=$(V)\n"
            "\t@$(CHECK) sample.c\n")
        log = self.paths["log"]
        log.write_text("probe output\n")
        checker = [sys.executable, "-c", "import json,sys; print(json.dumps(sys.argv[1:])); sys.exit(7)",
                   "--request", "a path with spaces", "-p=kernel", "a'b", "#x", "$a", "$(NAME)", "$@"]
        with patch.dict(os.environ, self.env, BUILD_JOBS="3", TARGET_KERNEL_RELEASE="test", clear=True):
            context = project.ops.build_context()["environment"]
            self.assertEqual(context["KERNEL_BUILD"], "/lib/modules/test/build")
            os.environ["KERNEL_BUILD"] = str(kernel)
            context = project.ops.build_context()["environment"]
            self.assertEqual(context["KERNEL_BUILD"], str(kernel))
            self.assertEqual(project.ops.kbuild_check([(self.root, checker, log)]), [2])
        lines = log.read_text().splitlines()
        self.assertEqual(lines[0], "probe output")
        self.assertIn(f"M={self.root}/src C=2 V=0", lines)
        self.assertTrue(any("-j3 " in line for line in lines))
        self.assertEqual(json.loads(next(line for line in lines if line.startswith("["))),
                         [*checker[3:], "sample.c"])

    def test_configuration_directory_is_resolved_once_from_the_git_root(self):
        self.checkout()
        relative = Path("tools/analysis settings")
        directory = self.root / relative
        directory.parent.mkdir()
        self.directory.rename(directory)
        shutil.copytree(KIT / "examples/source/scripts/analyzers", self.directory)
        self.assertIn("example-source", self.cli("project", "validate"))
        self.assertIn("example-library", self.cli("project", "validate", "--check-ops",
                                                "--config-dir", relative))
        for path in (relative, directory):
            with self.subTest(path=path):
                data, = json.loads(self.cli("policy", "show", "csa", "--format", "json",
                                           "--config-dir", path))
                self.assertEqual(Path(data["policy_file"]), directory / "csa/config.json")
                self.assertIn("src/library.c", self.cli("policy", "files", "csa", "--config-dir", path))
        external = self.root.parent / "shared settings"
        directory.rename(external)
        self.cli("project", "validate", "--config-dir", external, "--check-ops")
        project = discover(self.root, config_dir=external)
        self.assertEqual(project.ops.manifest, external / "project.json")
        self.assertEqual(project.ops.commands["build_context"]["command"][1], "scripts/analyzers/project_ops.py")

    def test_explicit_config_failure_never_uses_valid_default_files(self):
        self.checkout("source")
        for path in ("missing", "scripts", "scripts/analyzers/project.json", ""):
            for args in (("run", "all"), ("project", "validate"), ("policy", "validate")):
                with self.subTest(path=path, args=args):
                    output = self.cli(*args, "--config-dir", path, status=2)
                    self.assertRegex(output, "Missing project|config-dir requires")
        doc = json.loads(self.manifest.read_text())
        del doc["name"]
        self.manifest.write_text(json.dumps(doc))
        self.assertIn("missing project name", self.cli("project", "validate", status=2))

    def test_policy_fingerprint_identifies_the_selected_configuration(self):
        self.checkout()
        duplicate = self.root / "other"
        shutil.copytree(self.directory, duplicate)
        original = policy.describe("csa", self.root)["configuration_sha256"]
        with self.assertRaisesRegex(ValueError, "changed after planning"):
            AnalysisContext.create(discover(self.root, config_dir=duplicate), "csa", expected=original)

    def test_static_inspection_does_not_load_the_script(self):
        self.checkout()
        marker = forbid_execution(self.script)
        self.cli("project", "plan", "--format", "json")
        self.cli("project", "validate")
        self.cli("policy", "validate")
        self.cli("policy", "show", "csa")
        self.assertFalse(marker.exists())
        self.cli("project", "validate", "--check-ops")
        self.assertFalse(marker.exists())

    def test_unknown_manifest_field_stops_validation_before_project_commands(self):
        doc = self.checkout()
        self.manifest.write_text(json.dumps(dict(doc, build_varibles=[])))
        called = forbid_execution(self.script)
        output = self.cli("project", "validate", "--check-ops", status=2)
        self.assertIn("unknown fields build_varibles", output)
        self.assertFalse(called.exists())

    def test_missing_expected_config_stops_run_all(self):
        self.checkout()
        (self.directory / "csa/config.json").unlink()
        for args in (("project", "validate"), ("policy", "validate"), ("run", "all")):
            self.assertIn("missing analyzer configs ['csa']", self.cli(*args, status=2))
        self.assertFalse((self.root / "build").exists())

    def test_cppcheck_requires_explicit_targets_before_loading_project_code(self):
        doc = self.checkout()
        self.script.write_text("raise AssertionError()\n")
        targets = doc.pop("targets")
        self.manifest.write_text(json.dumps(doc))
        self.assertIn("compile_commands requires targets", self.cli("project", "validate", "--check-ops", status=2))
        self.manifest.write_text(json.dumps({key: value for key, value in doc.items() if key != "ops"}))
        self.assertIn("Cppcheck requires targets", self.cli("project", "validate", "--check-ops", status=2))
        self.assertEqual(discover(self.root).ops.targets, {})
        self.manifest.write_text(json.dumps(dict(doc, targets=targets)))
        path = self.directory / "cppcheck/config.json"
        config = json.loads(path.read_text())
        del config["profiles"][0]["build"]["target"]
        path.write_text(json.dumps(config))
        self.assertIn("missing build.target", self.cli("project", "validate", "--check-ops", status=2))

    def test_named_target_controls_profile_and_export(self):
        doc = self.checkout()
        settings = policy.resolve("cppcheck", self.root).settings["profiles"]["core"]
        self.assertEqual((settings["target"], settings["kind"]), ("library", "userspace"))
        with self.assertRaisesRegex(ValueError, "Invalid compilation scope"):
            discover(self.root).ops.compile_commands(scope="module", **self.paths)
        self.manifest.write_text(json.dumps(dict(doc, targets={"other": "userspace"})))
        self.assertIn("unknown compilation target", self.cli("project", "validate", status=2))
        self.manifest.write_text(json.dumps(doc))

    def test_invalid_registration(self):
        doc = self.checkout()
        ops = doc["ops"]
        for invalid in ({"analyzers": []}, {"analyzers": ["csa"]}, {"targets": {}},
                        {"targets": {"all": "kernel"}}, {"targets": {"foo": "unknown"}},
                        {"targets": {"../foo": "userspace"}}, {"version": True}, {"name": "../x"}, {"modules": ["/src"]},
                        {"typo": 1}, {"scopes": {"library": [".."]}}, {"ops": None},
                        {"ops": dict(ops, unexpected=True)}, {"ops": {"commands": []}},
                        {"ops": {"commands": {"unexpected": {"command": ["make"]}}}}):
            with self.subTest(fields=invalid), self.assertRaises(ValueError):
                self.manifest.write_text(json.dumps(doc | invalid))
                discover(self.root)
        self.manifest.write_text(json.dumps(doc))

    def test_manifest_identity_verified_by_coordinator_and_driver(self):
        self.checkout()
        project = discover(self.root)
        snapshot = policy.describe("csa", self.root)
        self.manifest.write_text(self.manifest.read_text() + "\n")
        with self.assertRaisesRegex(ValueError, "changed after planning"):
            project.ops.build_context()
        with self.assertRaisesRegex(ValueError, "changed after planning"):
            AnalysisContext.create(discover(self.root), "csa", expected=snapshot["configuration_sha256"])

    def test_worker_preserves_parent_state_and_validates_results(self):
        self.checkout()
        original = Path.cwd()
        self.script.write_text('''import os, json, sys
assert "osa_k" not in sys.modules
os.chdir("/")
os.environ["OSA_K_SAMPLE"] = "changed"
print(json.dumps({"environment": {"CC": "cc"}, "metadata": {"status": "example"}}))
''')
        with patch.dict(os.environ, OSA_K_SAMPLE="original"):
            self.assertEqual(discover(self.root).ops.build_context()["metadata"], {"status": "example"})
            self.assertEqual(Path.cwd(), original)
            self.assertEqual(os.environ["OSA_K_SAMPLE"], "original")
        for value in ("None", "{'environment': {}, 'metadata': 1}",
                      "{'environment': {'OSA_K_DIR': 'x'}, 'metadata': {}}"):
            self.script.write_text(f"import json\nprint(json.dumps({value}))\n")
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "build_context"):
                discover(self.root).ops.build_context()
        self.script.write_text("raise SystemExit(0)\n")
        with self.assertRaises(ValueError):
            discover(self.root).ops.build_context()

    def test_build_context_cannot_change_analysis_settings(self):
        doc = self.checkout()
        doc["extra_exclusions_env"] = "SKIP_DIRS"
        self.manifest.write_text(json.dumps(doc))
        project = discover(self.root)
        for key in ("SKIP_DIRS", "V", "CSA_CLANG"):
            with patch.object(type(project.ops), "build_context",
                              return_value={"environment": {key: "src"}, "metadata": {}}):
                with self.assertRaisesRegex(ValueError, key):
                    runner.prepare_build(project)

    @patch("osa_k.reporting.invocation.validate_invocation")
    def test_build_environment_reaches_only_dependent_workers(self, _validate):
        doc = self.checkout()
        doc["analyzers"].append("checkpatch")
        self.manifest.write_text(json.dumps(doc))
        shutil.copytree(KIT / "examples/source/scripts/analyzers/checkpatch",
                        self.directory / "checkpatch")
        path = self.directory / "checkpatch/config.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | {"scope": "library"}))
        project = discover(self.root)
        with patch.dict(os.environ, BUILD_JOBS="11", CC="original", V="0"), \
                patch.object(runner, "prepare_build", return_value=({}, {"CC": "other", "BUILD_JOBS": "1"}, {})), \
                patch.object(runner, "execute", return_value=0) as execute:
            self.assertEqual(runner.run_checks(project, ["csa", "checkpatch"], Selection(),
                                               jobs=2, verbose=True), 0)
            for call in execute.call_args_list:
                env = call.args[1].ops.environment
                self.assertEqual(env["CC"], "other" if call.args[2].tool == "csa" else "original")
                self.assertEqual((env["V"], env["BUILD_JOBS"]), ("1", "2"))
            self.assertEqual((os.environ["CC"], os.environ["V"], os.environ["BUILD_JOBS"]),
                             ("original", "0", "11"))

    @patch("osa_k.reporting.invocation.validate_invocation")
    def test_export_once_and_reuse_across_consumers(self, _validate):
        self.checkout()
        project = discover(self.root)
        self.cli("project", "validate", "--check-ops")
        with patch.dict(os.environ), patch.object(runner, "execute", return_value=0) as execute:
            self.assertEqual(runner.run_checks(project, project.spec.tools, Selection()), 0)
            self.assertEqual(execute.call_args.kwargs["build"]["language"], "C17")
            self.assertEqual(execute.call_count, 3)
            databases = {call.kwargs["shared"][0] for call in execute.call_args_list}
            database, = databases
            self.assertEqual(len(json.loads(database.read_text())), 1)
            receipt = json.loads(database.with_name("export.json").read_text())
            self.assertEqual(receipt["consumers"], ["clang-tidy", "cppcheck", "csa"])
            self.assertEqual(receipt["total_commands"], 1)
            self.assertEqual(list(database.parent.parent.glob("compilation/compile_commands.json")),
                             [database])
            self.script.write_text("raise AssertionError('supplied database needs no operations')\n")
            self.assertEqual(runner.run_checks(project, project.spec.tools, Selection(), database=database), 0)

    def test_invalid_checks_do_not_request_builds(self):
        self.checkout()
        project = discover(self.root)
        with patch.object(runner, "prepare_build") as prepare, patch.object(runner, "execute") as execute:
            for name, args in (("cppcheck", Selection(profile="unknown")), ("csa", Selection("files", ("src/library.c",))),
                               ("clang-tidy", Selection("files", ("src/library.c",)))):
                self.assertEqual(runner.run_checks(project, [name], args), 2)
            (self.directory / "csa/config.json").write_text("{}")
            self.assertEqual(runner.run_checks(project, ["csa"], Selection()), 2)
            prepare.assert_not_called()
            execute.assert_not_called()

    def test_failure_blocks_only_dependents(self):
        self.checkout()
        project = discover(self.root)
        shutil.copytree(KIT / "examples/source/scripts/analyzers/checkpatch",
                        self.directory / "checkpatch")
        path = self.directory / "checkpatch/config.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | {"scope": "library"}))
        for failure in ("build_context", "compile_commands"):
            with contextlib.redirect_stderr(io.StringIO()), patch.dict(os.environ), \
                    patch.object(type(project.ops), failure, side_effect=ValueError(failure)), \
                    patch.object(runner, "execute", return_value=0) as execute:
                self.assertEqual(runner.run_checks(project, (*project.spec.tools, "checkpatch"), Selection()), 2)
                self.assertEqual([call.args[2].tool for call in execute.call_args_list], ["checkpatch"])

    def test_kbuild_uses_the_project_tree_for_both_probes_and_builds(self):
        data = self.checkout("kbuild")
        data["ops"]["commands"]["kbuild_check"] = {"command": [sys.executable, str(self.script), "{log}", "{checker}"]}
        self.manifest.write_text(json.dumps(data))
        kernel = self.root / "src/../kernel"
        probe = kernel / "scripts/checker-valid.sh"
        probe.parent.mkdir(parents=True)
        probe.write_text('#!/bin/sh\nset -e\n"$@" /tmp/probe.c\necho 1\n')
        probe.chmod(0o755)
        self.env["KERNEL_BUILD"] = str(self.root / "stale")
        data_dir = self.root / "smatch_data"
        data_dir.mkdir()
        (data_dir / "kernel.unreachable.turn_off").touch()
        self.env["SMATCH_DATA_DIR"] = str(data_dir)
        for tool in ("sparse", "smatch"):
            binary = self.root / tool
            binary.write_text("#!/bin/sh\nexit 0\n")
            binary.chmod(0o755)
        self.script.write_text(r'''
import os, subprocess
from pathlib import Path

def build_context():
    with Path("calls").open("a") as calls:
        calls.write("context\n")
    return {"environment": {"KERNEL_BUILD": str(Path.cwd() / "src/../kernel")}, "metadata": {}}

def kbuild_check(*, checker, log):
    with Path("calls").open("a") as calls:
        calls.write(os.environ["KERNEL_BUILD"] + "\n")
    with Path(log).open("a") as stream:
        stream.write("  CHECK sample.c\n")
    subprocess.run([*checker, "sample.c"], cwd="src", check=True)
import json, sys
if len(sys.argv) == 1:
    print(json.dumps(build_context()))
else:
    kbuild_check(log=sys.argv[1], checker=sys.argv[2:])
''')
        self.cli("run", "all")
        self.assertEqual((self.root / "calls").read_text().splitlines(),
                         ["context", str(kernel), str(kernel)])
        reports = self.root / ".osa-k/reports"
        for tool in ("sparse", "smatch"):
            path, = reports.glob(f"run-*/reports/{tool}/run.json")
            data = json.loads(path.read_text())
            self.assertEqual(data["configuration"]["KERNEL_BUILD"], str(kernel))
            build = path.parent / f"artifacts/{tool}.build.log"
            self.assertIn(f"Kbuild checker validation: {probe}", build.read_text())

    def test_kbuild_runs_one_project_operation_and_requires_checker_evidence(self):
        doc = self.checkout()
        self.env["KERNEL_BUILD"] = str(self.root.parent)
        doc["analyzers"].append("sparse")
        doc["ops"]["commands"] = {"kbuild_check": {"command": [sys.executable, str(self.script), "{log}", "{checker}"]}}
        self.manifest.write_text(json.dumps(doc))
        (self.directory / "sparse").mkdir()
        (self.directory / "sparse/config.json").write_text(
            json.dumps(dict(scope="library", coverage="Module sources")))
        self.script.write_text(r'''
import fcntl, json, os, subprocess
from pathlib import Path
def kbuild_check(*, checker, log):
    request = json.loads(Path(checker[checker.index("--request") + 1]).read_text())
    assert request["analyzer"] == "sparse" and Path(request["records"]).is_dir()
    assert Path(log).is_absolute()
    with Path(".osa-k/kbuild.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with Path("calls").open("a") as calls:
            calls.write("check\n")
        source = Path.cwd() / "src/library.c"
        with Path(log).open("a") as stream:
            stream.write(f"  CHECK  {source}\n")
        if not os.getenv("OMIT_CHECK"):
            subprocess.run([*checker, str(source)], check=True)
import sys
kbuild_check(log=sys.argv[1], checker=sys.argv[2:])
sys.exit(int(os.getenv("STATUS", "0")))
''')
        binary = self.root / "sparse"
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
        external = self.root.parent / "external config"
        self.directory.rename(external)
        doc["ops"]["commands"]["kbuild_check"]["command"][1] = str(external / "project_ops.py")
        (external / "project.json").write_text(json.dumps(doc))
        command = ("run", "sparse", "--config-dir", external)
        self.cli(*command)
        self.assertEqual((self.root / "calls").read_text(), "check\n")
        path, = self.root.glob(".osa-k/reports/run-*/reports/sparse/run.json")
        data = json.loads(path.read_text())
        self.assertEqual(data["project"], doc["name"])
        self.assertEqual(data["config_dir"], str(external))
        self.assertEqual(data["project_info"]["ops_sha256"],
                         discover(self.root, config_dir=external).ops.digest)
        self.env.update(STATUS="7")
        self.cli(*command, status=2)
        second, = set(path.parents[3].glob("run-*/reports/sparse/run.json")) - {path}
        result = json.loads((second.parent / "artifacts/sparse.json").read_text())
        self.assertEqual(result["make_status"], 7)
        self.env.update(STATUS="0", OMIT_CHECK="1")
        self.assertIn("Missing checker record", self.cli(*command, status=2))
