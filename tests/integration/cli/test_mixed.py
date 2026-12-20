"""Public compiler evidence and selection checks using the mixed example."""

import hashlib
from compression import zstd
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

from tests.fixtures.managed import reindex, validate_report, validate_verification
from tests.fixtures.project import KIT
from tests.requirements import requires_cppcheck


class MixedTest(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.work / "project"
        shutil.copytree(KIT / "examples/mixed", self.root)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        self.index = self.work / "result.json"
        self.manifest = self.work / "export.json"
        self.database = self.work / "compile_commands.json"
        self.external = ["--compile-commands", self.database, "--compile-manifest", self.manifest]

    def cli(self, *args, status=0):
        result = subprocess.run([sys.executable, "-B", KIT / "osa-k", *args], cwd=self.root,
                                capture_output=True, timeout=60, text=True)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result.stdout

    def export(self, scope):
        output = self.cli("project", "compile-commands", "--scope", scope, "--output", self.database,
                          "--format", "json")
        self.manifest.write_text(output)
        return json.loads(output)

    def reports(self, *args, status=0):
        self.index = self.work / f"run-{len(list(self.work.iterdir()))}/result.json"
        self.cli("run", *args, "--run-dir", self.index.parent, "--jobs", "2", status=status)
        return {r["analyzer"]: self.index.parent / r["directory"] for r in json.loads(self.index.read_bytes())["reports"]}

    def sources(self, report):
        data = json.loads((report / "sources.json").read_bytes())
        Draft202012Validator(json.loads((KIT / "schemas/sources.schema.json").read_bytes())).validate(data)
        return data

    def replace_sources(self, directory, data):
        self.replace_evidence(directory, "sources.json", data)

    def replace_evidence(self, directory, path, data):
        raw = json.dumps(data).encode()
        (directory / path).write_bytes(zstd.compress(raw) if path.endswith(".zst") else raw)
        run = json.loads((directory / "run.json").read_bytes())
        run["evidence_sha256"][path] = hashlib.sha256((directory / path).read_bytes()).hexdigest()
        (directory / "run.json").write_text(json.dumps(run))
        reindex(directory)

    @unittest.skipUnless(shutil.which("clang") and shutil.which("clang-tidy"), "Clang tools absent")
    def test_relative_clang_tools_survive_switching_to_command_directories(self):
        self.export("all")
        root, self.root = self.root, self.work
        tools = self.work / "LLVM tools"
        tools.mkdir()
        for tool, variable, name in (("csa", "CSA_CLANG", "clang"), ("clang-tidy", "CLANG_TIDY", "clang-tidy")):
            path = tools / name
            path.symlink_to(shutil.which(name))
            args = ["--root", root, *self.external]
            for override in (str(path), f"./LLVM tools/{name}", name):
                with self.subTest(tool=tool, override=override), patch.dict(
                        os.environ, {variable: override, "PATH": "./LLVM tools:" + os.environ["PATH"]}):
                    result = self.cli("project", "probe", "--analyzer", tool, "--format", "json", *args)
                    self.assertEqual(json.loads(result)["analyzers"][tool]["executables"][override], str(path))
                    report = self.reports(tool, *args)[tool]
                    run = json.loads((report / "run.json").read_bytes())
                    self.assertEqual(run["tool"]["binary"], str(path))
                    ledger, = (report / "artifacts" / tool).glob(f"run-*/{tool}.json")
                    records = json.loads(ledger.read_bytes())["results"]
                    self.assertEqual(len(records), 5)
                    for record in records:
                        self.assertEqual(record["command"][0], str(path))

    @unittest.skipUnless(shutil.which("clang-tidy"), "clang-tidy absent")
    def test_warning_audit_requires_consistent_eligible_actions(self):
        config = self.root / "scripts/analyzers/clang-tidy/config.json"
        policy = json.loads(config.read_bytes())
        rule = dict(id="clang-diagnostic-sign-compare", requires_flag="-W", reason="Local ABI")
        policy["compiler_warnings"] = [dict(rule, file=f"src/{name}.c") for name in ("inactive", "shared")]
        config.write_text(json.dumps(policy))
        directory = self.reports("clang-tidy")["clang-tidy"]
        audit = ["policy", "audit", "clang-tidy", "--run", self.index.parent, "--format", "json"]
        self.assertEqual(json.loads(self.cli(*audit))["states"], {"partial": 2})
        path = "findings.json.zst"
        original = zstd.decompress((directory / path).read_bytes())
        for index, count in ((0, 1), (1, -1), (1, True), (1, "1"), (1, 6)):
            with self.subTest(index=index, count=count):
                data = json.loads(original)
                data["declarations"][f"compiler_warnings/{index}"]["eligible_actions"] = count
                self.replace_evidence(directory, path, data)
                self.cli(*audit, status=2)
                self.cli("report", "verify", "--run", self.index.parent, status=2)

    @requires_cppcheck("cc", "clang", "clang-tidy")
    def test_project_headers_follow_selected_targets_and_require_a_database(self):
        path = self.root / "scripts/analyzers/project.json"
        config = json.loads(path.read_bytes())
        item = dict(analyzers=["cppcheck", "csa", "clang-tidy"], targets=["us"],
                    header="absent-project-header.h", source_roots=["src"])
        config["requirements"] = [item]
        path.write_text(json.dumps(config))

        def probe(name, *args, status=0):
            output = self.cli("project", "probe", "--analyzer", name, "--format", "json", *args, status=status)
            return json.loads(output)["analyzers"][name]

        self.assertNotIn("header/" + item["header"], probe("cppcheck", "--profile", "driver")["deferred"])
        self.assertIn("header/" + item["header"], probe("cppcheck", "--profile", "app")["deferred"])
        self.assertFalse(self.database.exists())
        self.export("all")
        for tool in item["analyzers"]:
            selected = ("--profile", "driver") if tool == "cppcheck" else ("--scope", "ks")
            self.assertFalse(probe(tool, *selected, *self.external)["errors"])
            error, = probe(tool, *self.external, status=2)["errors"]
            self.assertEqual((error["kind"], error["name"]), ("project_dependency", item["header"]))
        directory = self.reports("cppcheck", "--profile", "app", *self.external, status=2)["cppcheck"]
        sources = self.sources(directory)
        self.assertIn("src/vendor.c", sources["excluded"])
        self.assertEqual(sources["compilation"]["policy_excluded"], ["src/vendor.c"])
        self.assertEqual(sources["coverage"]["excluded"], 1)
        rejection = json.loads(self.cli("report", "verify", "--run", self.index.parent,
                                        "--format", "json", status=2))
        self.assertEqual(rejection["state"], "incomplete")
        self.assertIn(item["header"], rejection["failures"][0]["message"])
        item["header"] = "stddef.h"
        path.write_text(json.dumps(config))
        self.export("all")
        for tool in item["analyzers"]:
            self.assertFalse(probe(tool, *self.external)["errors"])
        item["header"] = "../outside.h"
        path.write_text(json.dumps(config))
        self.cli("project", "validate", status=2)

    @requires_cppcheck("cc")
    def test_analyzer_models_cannot_supply_a_missing_dependency(self):
        project = self.root / "scripts/analyzers/project.json"
        config = json.loads(project.read_bytes())
        config["requirements"] = [dict(analyzers=["cppcheck"], targets=["ks"], header="vendor.h")]
        project.write_text(json.dumps(config))
        path = project.parent / "cppcheck/config.json"
        policy = json.loads(path.read_bytes())
        policy["profiles"][0]["build"]["include_dirs"] = ["models"]
        path.write_text(json.dumps(policy))
        (self.root / "models").mkdir()
        (self.root / "models/vendor.h").touch()
        self.export("all")
        args = ("--profile", "driver", *self.external)
        output = self.cli("project", "probe", "--analyzer", "cppcheck", "--format", "json", *args, status=2)
        error, = json.loads(output)["analyzers"]["cppcheck"]["errors"]
        self.assertEqual((error["kind"], error["name"]), ("project_dependency", "vendor.h"))
        directory = self.reports("cppcheck", *args, status=2)["cppcheck"]
        self.assertIn("vendor.h", json.loads((directory / "run.json").read_bytes())["failures"][0]["message"])

    @requires_cppcheck("cc")
    def test_probe_tracks_advisory_and_omission_headers_without_making_them_required(self):
        path = self.root / "scripts/analyzers/cppcheck/config.json"
        policy = json.loads(path.read_bytes())
        policy["advisories"] = [dict(id="unusedFunction", profiles=["app"],
                                     dependency_header="external.h", reason="SDK")]
        policy["omitted_system_headers"] = [dict(profiles=["app"], source_roots=["src"],
            dependency_headers=["implicit.h"], headers=["stdio.h"], reason="SDK")]
        path.write_text(json.dumps(policy))
        sdk = self.work / "sdk"
        sdk.mkdir()
        (sdk / "implicit.h").write_text("#include <stdio.h>\n")
        header = sdk / "external.h"

        def digest(profile="app"):
            args = ("--analyzer", "cppcheck", "--format", "json", "--profile", profile)
            data = json.loads(self.cli("project", "probe", *args, *self.external))
            return data["analyzers"]["cppcheck"]["observed_sha256"]

        with patch.dict(os.environ, CPATH=str(sdk), CFLAGS=f"-I{sdk}"):
            self.export("all")
            other = digest("driver")
            missing = digest()
            header.write_text("/* v1 */")
            first = digest()
            self.assertNotEqual(first, missing)
            self.assertEqual(first, digest())
            header.write_text("/* v2 */")
            second = digest()
            self.assertNotEqual(first, second)
            (sdk / "implicit.h").write_text("/* v2 */")
            self.assertNotEqual(second, digest())
            self.assertEqual(other, digest("driver"))
            run = self.reports("cppcheck", "--profile", "app", *self.external)["cppcheck"]
            self.assertIn(f"header/{header}", self.sources(run)["input_sha256"])

    @requires_cppcheck("cc")
    def test_implicit_headers_are_isolated_from_report_exclusions_and_keep_siblings(self):
        project = self.root / "scripts/analyzers/project.json"
        config = json.loads(project.read_bytes())
        config["exclude_directories"] = [dict(path="build", unless_env="", submodule=False, reason="Generated.")]
        config["requirements"] = [dict(analyzers=["cppcheck"], targets=["us"], header=f"vendor/{h}.h")
                                  for h in ("a", "b")]
        project.write_text(json.dumps(config))
        path = project.parent / "cppcheck/config.json"
        policy = json.loads(path.read_bytes())
        policy["enabled"].extend(["information", "missingInclude"])
        path.write_text(json.dumps(policy))
        sdk = self.work / "sdk"
        (sdk / "vendor").mkdir(parents=True)
        (sdk / "vendor/b.h").touch()
        (self.root / "src/userspace.c").write_text("#include <vendor/a.h>\nint f(void) { return 1; }\n")
        temp = self.root / "build/tmp"
        temp.mkdir(parents=True)
        with patch.dict(os.environ, CPATH=str(sdk), TMPDIR=str(temp)):
            for name, include, status in (("unknown", "<absent_sdk.h>", 2), ("sibling", '"b.h"', 0)):
                (sdk / "vendor/a.h").write_text(f"#include {include}\n")
                for location in ((), ("--run-dir", self.work / name)):
                    output = self.cli("run", "cppcheck", "--profile", "app", "--jobs", "2", *location, status=status)
                    self.assertEqual("missingIncludeSystem" in output, bool(status), output)

    @requires_cppcheck("cc")
    def test_verify_validates_measurements_before_returning_the_index(self):
        self.export("all")
        directory = self.reports("cppcheck", *self.external)["cppcheck"]
        args = ("report", "verify", "--run", self.index.parent, "--format", "json")
        self.manifest.unlink()
        error = json.loads(self.cli(*args, "--compile-manifest", self.manifest, status=2))
        self.assertEqual(error["state"], "expectation_failed")
        data = json.loads(self.index.read_bytes())
        data["timing"] = {}
        self.index.write_text(json.dumps(data))
        self.cli(*args)
        for phase in (True, {"cpu_seconds": 0}, {"wall_seconds": -1, "cpu_seconds": 1},
                      {"wall_seconds": 0, "cpu_seconds": False}):
            data["timing"] = {"planning": phase}
            self.index.write_text(json.dumps(data))
            self.assertEqual(json.loads(self.cli(*args, status=2))["state"], "invalid")
        data["timing"] = {}
        self.index.write_text(json.dumps(data))
        path = directory / "run.json"
        run = json.loads(path.read_bytes())
        run["timing"]["batches"][0]["batch"] = 0
        path.write_text(json.dumps(run))
        reindex(directory)
        self.assertEqual(json.loads(self.cli(*args, status=2))["state"], "invalid")

    def test_plan_needs_no_build_and_resolves_targets_from_selected_profiles(self):
        def plan(*args):
            data = json.loads(self.cli("project", "plan", "--format", "json", *args))
            schema = json.loads((KIT / "schemas/project-plan.schema.json").read_bytes())
            Draft202012Validator(schema).validate(data)
            return data

        script = self.root / "scripts/analyzers/export.py"
        script.write_text("raise RuntimeError('must not build')\n")
        all_tools = plan()
        self.assertEqual(all_tools["export_scope"], "all")
        self.assertEqual(all_tools["consumers"], ["clang-tidy", "cppcheck", "csa"])
        scope = plan("--analyzer", "cppcheck", "--profile", "app")
        self.assertEqual(scope["export_scope"], "us")
        self.assertEqual(scope["checks"]["cppcheck"]["targets"], {"app": "us"})
        self.assertEqual(plan("--analyzer", "csa", "--scope", "ks")["export_scope"], "ks")
        self.assertFalse((self.root / "build").exists())
        self.cli("project", "plan", "--analyzer", "cppcheck", "--profile", "typo", status=2)
        self.cli("project", "plan", "--scope", "ks", status=2)

    def test_verify_export_without_checkout(self):
        with patch.dict(os.environ, CC="cc"):
            manifest = self.export("all")
        self.root = self.work
        shutil.rmtree(self.work / "project")
        args = ["project", "verify-commands", "--project", "example-mixed", "--format", "json", *self.external]
        self.assertEqual(json.loads(self.cli(*args)), manifest)
        self.assertEqual(json.loads(self.cli(*args, "--expect-build", "CC=cc")), manifest)
        for mismatch in ("CC=gcc", "CC", "CC=", "UNKNOWN="):
            self.cli(*args, "--expect-build", "CC=cc", "--expect-build", mismatch, status=2)
        self.cli(*args, "--scope", "us", status=2)
        for changes in ({"unique_sources": 2}, {"command_targets": manifest["command_targets"][::-1]},
                        {"total_commands": 5}, {"state": "started"}, {"project": "another"}):
            self.manifest.write_text(json.dumps(manifest | changes))
            self.cli(*args, status=2)
        self.manifest.write_text(json.dumps(manifest))
        self.database.write_bytes(self.database.read_bytes() + b" ")
        self.cli(*args, status=2)

    def test_build_checks_expected_objects_independently(self):
        self.assertEqual(self.export("all")["command_targets"], ["ks", "ks", "us", "us", "us", "us"])
        saved = self.database.read_bytes()
        makefile = self.root / "Makefile"
        makefile.write_text(makefile.read_text().replace("us: shared.o static.o", "us: shared.o"))
        self.cli("project", "compile-commands", "--output", self.database, status=2)
        self.assertEqual(self.database.read_bytes(), saved)

    @requires_cppcheck("cc", "clang", "clang-tidy")
    def test_supplied_export_must_remain_identical_across_workers(self):
        self.export("all")
        reports = self.reports("all", *self.external)
        directory = reports["cppcheck"]
        self.cli("report", "verify", "--run", self.index.parent)
        for key in ("database/all", "command_targets/all", "binding/all"):
            data = self.sources(directory)
            saved = self.sources(directory)
            data["input_sha256"][key] = "0" * 64
            self.replace_sources(directory, data)
            self.cli("report", "verify", "--run", self.index.parent, status=2)
            self.replace_sources(directory, saved)
        del saved["input_sha256"]["binding/all"]
        self.replace_sources(directory, saved)
        self.cli("report", "verify", "--run", self.index.parent, status=2)

    @requires_cppcheck("cc", "clang", "clang-tidy")
    def test_shared_actions_and_distinct_paths(self):
        for tool in ("clang-tidy", "csa"):
            path = self.root / "scripts/analyzers" / tool / "config.json"
            config = json.loads(path.read_bytes())
            config["anchors"] = [dict(origin="project", file="src/shared.c", source=["call();"],
                                      rule="example", message="test", reason="Reviewed call.")]
            path.write_text(json.dumps(config))
        reports = self.reports("all", "--require-coverage", "--audit")
        self.assertEqual(set(reports), {"clang-tidy", "csa", "cppcheck"})
        result = json.loads(self.cli("report", "verify", "--run", self.index.parent,
                                     "--examples", "3", "--format", "json"))
        validate_verification(result)
        self.assertEqual(result["runs"].keys(), reports.keys())
        for summary in result["runs"].values():
            self.assertEqual(summary["diagnostics"]["examples"], [])
        cppcheck = result["runs"]["cppcheck"]
        self.assertNotIn("batches", cppcheck["timing"])
        self.assertEqual(cppcheck["slowest_operations"][0]["kind"], "batch")
        exports = set()
        for tool, directory in reports.items():
            validate_report(directory)
            if tool != "cppcheck":
                audit = json.loads((directory / "audit.json").read_bytes())
                self.assertIn("anchor", [entry["scope"] for entry in audit["declarations"]])
            run = json.loads((directory / "run.json").read_bytes())
            exports.add(run["compilation"]["manifest"])
            data = self.sources(directory)
            self.assertEqual(data["coverage"], dict(unit="translation_unit", selected=5, completed=5,
                                                     excluded=1, failed=0))
            self.assertEqual(data["completed"], ["src/kernel.c", "src/shared.c", "src/userspace.c"])
            detail = data["compilation"]
            self.assertEqual(detail["inactive"], ["src/inactive.c"])
            self.assertEqual(detail["policy_excluded"], ["src/vendor.c"])
            self.assertEqual(detail["other_targets"], [])
            rows = {r["target"]: r for r in detail["inputs"]}
            self.assertEqual(rows["us"]["selected"], [2, 3, 4])
            self.assertEqual(rows["us"]["excluded"], [5])
            self.assertEqual(rows["ks"]["completed"], [0, 1])
            self.assertEqual(rows["ks"]["other_targets"], ["src/userspace.c"])
            self.assertEqual(rows["us"]["other_targets"], ["src/kernel.c"])
            self.assertEqual(rows["ks"]["missing"], ["src/inactive.c"])
            self.cli("report", "verify", "--run", directory.parents[1], "--require-full",
                     "--compile-manifest", run["compilation"]["manifest"])
            saved = self.sources(directory)
            rows["ks"].update(selected=[0, 2], completed=[0, 2])
            self.replace_sources(directory, data)
            self.cli("report", "verify", "--run", directory.parents[1], "--require-full", status=2)
            self.replace_sources(directory, saved)

            # Omit only the non-PIC action. Keep every path, counter and checksum consistent.
            rows["ks"].update(selected=[0, 1], completed=[0, 1])
            rows["us"].update(selected=[2, 4], completed=[2, 4])
            data["coverage"].update(selected=4, completed=4)
            run["coverage"] = data["coverage"]
            (directory / "run.json").write_text(json.dumps(run))
            self.replace_sources(directory, data)
            self.cli("report", "verify", "--run", directory.parents[1], "--require-full", status=2)
            run["coverage"] = saved["coverage"]
            (directory / "run.json").write_text(json.dumps(run))
            self.replace_sources(directory, saved)
        self.assertEqual(len(exports), 1)
        shared = self.index.parent / "compilation/compile_commands.json"
        shared.write_bytes(shared.read_bytes() + b" ")
        self.cli("report", "verify", "--run", self.index.parent, status=2)

    @requires_cppcheck("cc", "make")
    def test_target_profiles_can_consist_entirely_of_generated_inputs(self):
        (self.root / ".gitignore").write_text("src/*.c\n")
        subprocess.run(["git", "rm", "--cached", "-q", "src/*.c"], cwd=self.root, check=True)
        generated = self.root / "src/shared.c"
        generated.write_text(generated.read_text() + "\n#if __has_attribute(alloc_size)\n#endif\n")
        args = ("--analyzer", "cppcheck")
        plan = json.loads(self.cli("project", "plan", *args, "--format", "json"))
        self.assertEqual(plan["export_scope"], "all")
        self.export("all")
        self.cli("project", "probe", *args, *self.external)
        directory = self.reports("cppcheck", *self.external, "--require-coverage")["cppcheck"]
        data = self.sources(directory)
        self.assertEqual(data["coverage"]["completed"], 5)
        self.assertEqual(data["completed"], ["src/kernel.c", "src/shared.c", "src/userspace.c"])
        rows = json.loads((directory / "artifacts/cppcheck.json").read_bytes())["profiles"]
        self.assertTrue(rows)
        for row in rows:
            self.assertTrue(row["compiler_contexts"])
            for context in row["compiler_contexts"]:
                self.assertIn(dict(query="__has_attribute", argument="alloc_size", value=1),
                              context["features"])
        moved = self.index.parent.rename(self.work / "moved")
        self.cli("report", "verify", "--run", moved, "--require-full", "--require-coverage")

    @requires_cppcheck("cc", "make")
    def test_feature_queries_follow_shared_models_without_forcing_another_profile(self):
        config = self.root / "scripts/analyzers/cppcheck/config.json"
        policy = json.loads(config.read_bytes())
        driver = config.with_name("driver.h")
        common = config.with_name("common.h")
        driver.write_text('#if __has_attribute(unused)\n#include "common.h"\n#endif\n')
        common.write_text("#if __has_attribute(alloc_size)\n#define HAS_ALLOC_SIZE 1\n#endif\n")
        (self.root / "src/kernel.c").write_text(
            "#ifdef HAS_ALLOC_SIZE\nint kernel_value(void) { int *p = 0; return *p; }\n"
            "#else\nint kernel_value(void) { return 0; }\n#endif\n")
        policy["models"] = []
        for row, path in zip(policy["profiles"], (driver, common), strict=True):
            policy["models"].append(dict(name=path.stem, path=str(path.relative_to(self.root)),
                                         reason="Model compiler attributes."))
            row["build"]["forced_include"] = dict(model=path.stem, when_exists="src/shared.c")
        config.write_text(json.dumps(policy))
        for args in (("--profile", "driver"), ()):
            with self.subTest(args=args):
                directory = self.reports("cppcheck", *args, "--require-coverage", status=1)["cppcheck"]
                self.assertEqual(self.sources(directory)["coverage"]["completed"], 2 if args else 5)
                self.assertIn("[nullPointer]", (directory / "summary.log").read_text())
                rows = json.loads((directory / "artifacts/cppcheck.json").read_bytes())["profiles"]
                self.assertEqual({row["profile"] for row in rows}, {"driver"} if args else {"driver", "app"})
                for row in rows:
                    model = driver if row["profile"] == "driver" else common
                    self.assertEqual([arg for arg in row["command"] if arg.startswith("--include=")],
                                     [f"--include={model}"])
                    self.assertTrue(row["compiler_contexts"])
                    for context in row["compiler_contexts"]:
                        self.assertIn(dict(query="__has_attribute", argument="alloc_size", value=1),
                                      context["features"])

    @requires_cppcheck("cc", "make")
    def test_generated_profile_cannot_hide_a_frontend_error(self):
        generated = self.root / "src/generated"
        generated.mkdir()
        (self.root / ".gitignore").write_text("src/generated/\n")
        (generated / "userspace.c").write_text('#include "missing_table_api.h"\n')
        for script in ("Makefile", "scripts/analyzers/export.py"):
            path = self.root / script
            path.write_text(path.read_text().replace("userspace.c", "generated/userspace.c"))
        config = self.root / "scripts/analyzers/cppcheck/config.json"
        policy = json.loads(config.read_bytes())
        policy["profiles"][1]["roots"] = ["src/generated"]
        config.write_text(json.dumps(policy))
        report = self.reports("cppcheck", "--require-coverage", status=2)["cppcheck"]
        run = json.loads((report / "run.json").read_bytes())
        self.assertEqual(run["outcome"], "incomplete")
        self.assertTrue(any(f["profile"] == "app" and "missing_table_api.h" in f["message"]
                            for f in run["failures"]), run["failures"])

    @requires_cppcheck("cc")
    def test_ignored_compiler_input_is_in_the_saved_policy_and_audit(self):
        name = "src/userspace.c"
        (self.root / ".gitignore").write_text(name + "\n")
        subprocess.run(["git", "rm", "--cached", "-q", name],
                       cwd=self.root, check=True)
        path = self.root / name
        path.write_text("/* cppcheck-suppress unusedVariable ; fixture */\n"
                        "int main(void) { int value; return 0; }\n")
        directory = self.reports("cppcheck", name, "--audit")["cppcheck"]
        entry, = json.loads((directory / "policy.json").read_bytes())["inline_exceptions"]
        self.assertEqual(entry["file"], name)
        native, = json.loads((directory / "audit.json").read_bytes())["native_declarations"]
        self.assertEqual(native["file"], name)
        self.assertEqual(native["rule"], "unusedVariable")

    @unittest.skipUnless(shutil.which("clang") and shutil.which("clang-tidy"), "Clang tools absent")
    def test_clang_validates_generated_declarations_once_across_targets(self):
        name = "src/shared.c"
        (self.root / ".gitignore").write_text(name + "\n")
        subprocess.run(["git", "rm", "--cached", "-q", name], cwd=self.root, check=True)
        path = self.root / name
        original = path.read_text()
        self.export("all")
        cases = [
            ("clang-tidy", "NOLINTNEXTLINE(bugprone-sizeof-expression)", "native_declarations"),
            ("csa", "csa-suppress core.NullDereference", "declarations"),
        ]
        for tool, marker, key in cases:
            with self.subTest(tool=tool):
                path.write_text(f"/* {marker} */\n{original}")
                invalid = self.reports(tool, *self.external, status=2)[tool]
                failures = json.loads((invalid / "run.json").read_bytes())["failures"]
                self.assertTrue(any(f"{name}:1:" in failure["message"] for failure in failures), failures)
                path.write_text(f"/* {marker} ; Generated API. */\n{original}")
                directory = self.reports(tool, *self.external, "--audit")[tool]
                self.assertEqual(self.sources(directory)["coverage"]["completed"], 5)
                entry, = json.loads((directory / "policy.json").read_bytes())["inline_exceptions"]
                self.assertEqual(entry["file"], name)
                declaration, = json.loads((directory / "audit.json").read_bytes())[key]
                self.assertEqual(declaration["file"], name)

    @requires_cppcheck("cc")
    def test_file_alias_uses_the_exported_source_for_offline_verification(self):
        alias = self.root / "src/alias.c"
        alias.symlink_to("shared.c")
        directory = self.reports("cppcheck", "src/alias.c")["cppcheck"]
        data = self.sources(directory)
        self.assertEqual(data["selection"], dict(mode="files", files=["src/alias.c"],
                                                resolved_files=["src/shared.c"]))
        self.assertEqual(data["coverage"]["completed"], 3)
        alias.unlink()
        self.cli("report", "verify", "--run", self.index.parent, "--require-coverage")

    @requires_cppcheck("cc")
    def test_explicit_source_requires_a_verified_owner(self):
        for name, count in (("userspace", 1), ("kernel", 1), ("shared", 3)):
            directory = self.reports("cppcheck", f"src/{name}.c")["cppcheck"]
            data = self.sources(directory)
            self.assertEqual(data["coverage"]["completed"], count)
            self.assertEqual(data["coverage"]["excluded"], 0)
            self.assertEqual(data["selected"], [f"src/{name}.c"])
            rows = {r["target"]: r for r in data["compilation"]["inputs"]}
            self.assertEqual(set(rows), {"ks", "us"})
            if name != "shared":
                absent = rows["ks" if name == "userspace" else "us"]
                self.assertEqual(absent["selected"], [])
                self.assertEqual(absent["other_targets"], [f"src/{name}.c"])
                self.assertEqual(absent["missing"], [])
                self.cli("report", "verify", "--run", directory.parents[1], "--require-coverage")
                data["compilation"]["inputs"].remove(absent)
                self.replace_sources(directory, data)
                self.cli("report", "verify", "--run", directory.parents[1], status=2)
        self.reports("cppcheck", "src/inactive.c", status=2)
        self.reports("cppcheck", "--profile", "driver", "src/userspace.c", status=2)
        config = self.root / "scripts/analyzers/cppcheck/config.json"
        settings = json.loads(config.read_bytes())
        settings["profiles"][1]["build"]["source_inventory"] = "tracked"
        config.write_text(json.dumps(settings))
        self.reports("cppcheck", "src/kernel.c", status=2)

    @unittest.skipUnless(shutil.which("clang"), "clang not found")
    def test_archive_confirms_producer_variables_independently_of_the_caller(self):
        path = self.root / "scripts/analyzers/project.json"
        project = json.loads(path.read_bytes())
        project["build_variables"] += ["FLAVOR", "EMPTY", "ABSENT"]
        path.write_text(json.dumps(project))
        with patch.dict(os.environ, CC="cc", FLAVOR="fast=1", EMPTY=""):
            os.environ.pop("ABSENT", None)
            export = self.export("all")
        with patch.dict(os.environ, FLAVOR="slow"):
            self.reports("csa", *self.external)
        archive = self.work / "run.tar.zst"
        self.cli("report", "pack", "--run", self.index.parent, "--output", archive)
        shutil.rmtree(self.index.parent)
        self.database.unlink()
        self.manifest.unlink()
        verify = ["report", "verify", "--run", archive, "--format", "json"]
        result = json.loads(self.cli(*verify, "--expect-build", "CC=cc", "--expect-build", "FLAVOR=fast=1",
                                     "--expect-build", "EMPTY="))
        self.assertEqual(result["compilation"], {key: export[key] for key in ("scope", "producer", "binding_sha256")})
        for item in ("FLAVOR=slow", "ABSENT=", "MISSING=", "FLAVOR", "=value"):
            error = json.loads(self.cli(*verify, "--expect-build", item, status=2))
            self.assertEqual(error["state"], "expectation_failed")

    @requires_cppcheck("cc")
    def test_only_complete_profiles_accept_a_matching_export(self):
        for target in ("all", "us"):
            manifest = self.export(target)
            args = ["cppcheck", "--profile", "app", *self.external]
            directory = self.reports(*args)["cppcheck"]
            verify = ["report", "verify", "--run", directory.parents[1], "--require-profile", "app"]
            self.cli(*verify, "--compile-manifest", self.manifest, "--expect-database", self.database)
            self.cli(*verify, "--expect-database", self.manifest, status=2)
            self.cli("project", "probe", "--analyzer", "cppcheck", "--profile", "app", *self.external)
            self.cli("report", "verify", "--run", directory.parents[1], "--require-profile", "driver", status=2)
            self.cli("report", "verify", "--run", directory.parents[1], "--require-full", status=2)
            self.cli("report", "verify", "--run", directory.parents[1], "--require-scope", "us", status=2)
            data = self.sources(directory)
            self.assertEqual(data["coverage"]["excluded"], 1)
            detail = data["compilation"]
            if target == "us":
                self.assertEqual(detail["unobserved"], ["src/inactive.c", "src/kernel.c"])
                self.assertFalse(detail["inactive"])
            else:
                self.assertEqual(detail["other_targets"], ["src/kernel.c"])
                self.manifest.write_text(json.dumps(dict(manifest, command_targets=manifest["command_targets"][::-1])))
                self.cli(*verify, "--compile-manifest", self.manifest, status=2)
            self.manifest.write_text(json.dumps(dict(manifest, sha256="0" * 64)))
            self.cli(*verify, "--compile-manifest", self.manifest, status=2)
        partial = self.reports("cppcheck", "--profile", "app", "src/shared.c")["cppcheck"]
        self.cli("report", "verify", "--run", partial.parents[1], "--require-profile", "app", status=2)
        self.cli("report", "verify", "--run", partial.parents[1], "--require-coverage")

    @requires_cppcheck("cc")
    def test_profile_verification_rejects_conflicting_paths_and_missing_tracked_inputs(self):
        directory = self.reports("cppcheck", "--profile", "app")["cppcheck"]
        verify = ["report", "verify", "--run", directory.parents[1], "--require-profile", "app"]
        data = self.sources(directory)
        row, = data["compilation"]["inputs"]
        self.assertIn("src/inactive.c", row["missing"])
        row["missing"].append("src/userspace.c")
        self.replace_sources(directory, data)
        self.cli(*verify, status=2)
        row["missing"].remove("src/userspace.c")
        self.replace_sources(directory, data)
        self.cli(*verify)

        policy = directory / "policy.json"
        config = json.loads(policy.read_bytes())
        config["tool_setup"]["profiles"]["app"]["source_inventory"] = "tracked"
        policy.write_text(json.dumps(config))
        run = json.loads((directory / "run.json").read_bytes())
        run["evidence_sha256"]["policy.json"] = hashlib.sha256(policy.read_bytes()).hexdigest()
        (directory / "run.json").write_text(json.dumps(run))
        reindex(directory)
        self.cli(*verify, status=2)

    @requires_cppcheck("cc")
    def test_invalid_batch_evidence_is_rejected_even_with_new_checksum(self):
        directory = self.reports("cppcheck", "--profile", "app")["cppcheck"]
        verify = ["report", "verify", "--run", directory.parents[1], "--require-profile", "app"]
        self.cli(*verify)
        data = self.sources(directory)
        data["compilation"]["inputs"][0]["completed"] = [0, 0, 2]
        self.replace_sources(directory, data)
        self.cli(*verify, status=2)

    @unittest.skipUnless(shutil.which("clang") and shutil.which("clang-tidy"), "Clang tools absent")
    def test_conflicting_model_keeps_all_selected_and_excluded_actions(self):
        makefile = self.root / "Makefile"
        makefile.write_text(makefile.read_text() + "\nks: CPPFLAGS += -nobuiltininc\n")
        for tool in ("csa", "clang-tidy"):
            with self.subTest(tool=tool):
                directory = self.reports(tool, status=2)[tool]
                run = json.loads((directory / "run.json").read_bytes())
                self.assertIn("-nobuiltininc", " ".join(item["message"] for item in run["failures"]))
                data = self.sources(directory)
                self.assertEqual(data["coverage"], dict(unit="translation_unit", selected=5, completed=0,
                                                         failed=5, excluded=1))
                self.assertEqual(run["coverage"], data["coverage"])
                self.assertEqual(data["selected"], ["src/kernel.c", "src/shared.c", "src/userspace.c"])
                self.assertEqual(data["completed"], [])
                self.assertEqual(data["compilation"]["policy_excluded"], ["src/vendor.c"])
                self.assertEqual(data["compilation"]["inactive"], ["src/inactive.c"])

    @unittest.skipUnless(shutil.which("clang-tidy"), "clang-tidy absent")
    def test_tidy_checks_native_exceptions_in_active_models_only(self):
        name = "scripts/analyzers/kernel.h"
        header = self.root / name
        text = header.read_text()
        marker = "// NOLINTNEXTLINE(bugprone-sizeof-expression)"
        header.write_text(text.replace("typedef", marker + "\ntypedef"))
        exceptions = ["policy", "exceptions", "clang-tidy", "--format", "json"]
        self.cli(*exceptions, status=2)
        self.cli("run", "clang-tidy", "--scope", "ks", "--run-dir", self.work / "invalid", status=2)
        us = self.reports("clang-tidy", "--scope", "us")["clang-tidy"]
        self.assertEqual(json.loads((us / "policy.json").read_bytes())["inline_exceptions"], [])

        header.write_text(text.replace("typedef", marker + " ; Kernel ABI\ntypedef"))
        policy, = json.loads(self.cli(*exceptions))
        entry, = policy["inline_exceptions"]
        self.assertEqual((entry["file"], entry["reason"], entry["selected_by_policy"]), (name, "Kernel ABI", True))
        ks = self.reports("clang-tidy", "--scope", "ks")["clang-tidy"]
        native, = (ks / "artifacts/clang-tidy").glob("run-*/clang-tidy.json")
        self.assertEqual(json.loads(native.read_bytes())["source_exceptions"], [entry])
        audit = self.cli("policy", "audit", "clang-tidy", "--run", self.index.parent, "--format", "json")
        declaration, = json.loads(audit)["native_declarations"]
        self.assertEqual(declaration, dict(entry, state="unobservable", matches=None, applied=None))

    @unittest.skipUnless(shutil.which("clang") and shutil.which("clang-tidy"), "Clang tools absent")
    def test_clang_model_is_applied_after_export_to_matching_actions_only(self):
        manifest = self.root / "scripts/analyzers/project.json"
        config = json.loads(manifest.read_bytes())
        header, = config["clang_includes"]
        path = self.root / "model with spaces.h"
        (self.root / header["path"]).rename(path)
        header["path"] = path.name
        manifest.write_text(json.dumps(config))
        self.export("all")
        before = self.database.read_bytes()
        self.assertNotIn(path.name.encode(), before)
        for tool in ("csa", "clang-tidy"):
            report = self.reports(tool, *self.external)[tool]
            policy = json.loads((report / "policy.json").read_bytes())
            self.assertEqual(policy["native_files_sha256"][path.name], hashlib.sha256(path.read_bytes()).hexdigest())
            ledger, = (report / "artifacts" / tool).glob(f"run-*/{tool}.json")
            records = json.loads(ledger.read_bytes())["results"]
            self.assertEqual(len(records), 5)
            for row in records:
                kernel = row["target"] == "ks"
                self.assertEqual("-nostdinc" in row["original"], kernel)
                self.assertNotIn("-nostdinc", row["command"])
                self.assertEqual("-nostdlibinc" in row["command"], kernel)
                self.assertEqual(str(path) in row["command"], kernel)
                self.assertEqual(header["reason"] in [r["reason"] for r in row["added"]], kernel)
        self.assertEqual(self.database.read_bytes(), before)
        path.unlink()
        for tool in ("csa", "clang-tidy"):
            self.reports(tool, "--scope", "us", *self.external)
            self.cli("project", "probe", "--analyzer", tool, "--scope", "ks", *self.external, status=2)
            self.cli("run", tool, "--scope", "ks", "--run-dir", self.work / tool, *self.external, status=2)

    @unittest.skipUnless(shutil.which("clang-tidy"), "clang-tidy absent")
    def test_model_change_during_analysis_invalidates_completed_commands(self):
        tool = self.work / "clang-tidy"
        tool.write_text(f"""#!/bin/sh
"{shutil.which("clang-tidy")}" "$@" || exit $?
case "$*" in *-include*) echo '/* changed */' >> scripts/analyzers/kernel.h ;; esac
""")
        tool.chmod(0o755)
        with patch.dict(os.environ, CLANG_TIDY=str(tool)):
            output = self.cli("run", "clang-tidy", "--scope", "ks", "--jobs", "1",
                              "--run-dir", self.work / "drift", status=2)
        self.assertIn("models changed after planning", output)

    @unittest.skipUnless(shutil.which("clang") and shutil.which("clang-tidy"), "Clang tools absent")
    def test_clang_scope_and_matching_manifest(self):
        for target in ("all", "ks"):
            self.export(target)
            for tool in ("csa", "clang-tidy"):
                report = self.reports(tool, "--scope", "ks", *self.external)[tool]
                self.cli("report", "verify", "--run", report.parents[1], "--require-scope", "ks",
                         "--compile-manifest", self.manifest)
                self.cli("report", "verify", "--run", report.parents[1], "--require-scope", "us", status=2)
                self.cli("report", "verify", "--run", report.parents[1], "--require-full", status=2)
                self.assertEqual(self.sources(report)["coverage"]["excluded"], 0)

    @requires_cppcheck("cc")
    def test_failed_first_batch_keeps_the_full_denominator(self):
        makefile = self.root / "Makefile"
        makefile.write_text(makefile.read_text() + "\nshared.o: CC = missing-compiler-for-test\n")
        report = self.reports("cppcheck", "--profile", "app", status=2)["cppcheck"]
        data = self.sources(report)
        self.assertEqual(data["coverage"], dict(unit="translation_unit", selected=3, completed=0,
                                                 failed=3, excluded=1))
        self.assertEqual(data["compilation"]["inputs"][0]["selected"], [0, 1, 2])
        self.assertEqual(data["completed"], [])
        self.cli("report", "verify", "--run", report.parents[1], "--require-profile", "app", status=2)

    @requires_cppcheck("cc")
    def test_grouped_view_is_offline_and_preserves_every_hit(self):
        (self.root / "src/shared.c").write_text("int bad(void) { return *(int *)0; }\n")
        report = self.reports("cppcheck", status=1)["cppcheck"]
        (self.root / "scripts/analyzers/project.json").unlink()
        args = ["report", "findings", "--run", report.parents[1]]
        raw = json.loads(self.cli(*args, "--format", "json"))
        grouped = json.loads(self.cli(*args, "--grouped", "--format", "json"))
        self.assertEqual(raw["counts"], grouped["counts"])
        archive = self.work / "findings.tar.zst"
        self.cli("report", "pack", "--run", report.parents[1], "--output", archive)
        summary = json.loads(self.cli("report", "verify", "--run", archive, "--examples", "1",
                                      "--format", "json", status=1))["runs"]["cppcheck"]
        example, = summary["diagnostics"]["examples"]
        self.assertEqual(example["active_occurrences"], 3)
        self.assertEqual(summary["findings"], raw["counts"]["active"])
        self.assertNotIn("context", example)
        hits = [o for group in grouped["groups"] for o in group["occurrences"]]
        self.assertEqual(sorted(o["index"] for o in hits), list(range(len(raw["findings"]))))
        self.assertTrue(any(g["active"] == 3 for g in grouped["groups"]))
        self.assertIn("Unique groups:", self.cli(*args, "--grouped"))
        self.cli("report", "verify", "--run", report.parents[1], "--require-full", status=1)
        (report / "findings.json.zst").write_text("{}")
        self.cli(*args, "--grouped", status=2)
