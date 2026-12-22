"""One physical C file can have independent kernel and userspace build actions."""

from compression import zstd
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from osa_k.compilation.manifest import bind, binding_digest, verify_commands
from osa_k.project import discover
from osa_k.reporting.audit import audit
from osa_k.reporting.archive import pack
from osa_k.reporting.invocation import read_invocation, saved_report
from tests.fixtures.managed import ManagedProject, reindex
from tests.fixtures.project import KIT, profile
from tests.requirements import requires_cppcheck


EXPORTER = """
import json
from pathlib import Path


def compile_commands(scope, output, log):
    with Path("calls").open("a") as stream:
        print(scope, file=stream)
    rows, targets = [], []
    for target, flag in [("driver", "-DKS=1"), ("programs", "-DUS=1"),
                         ("driver", "-DKS=2"), ("programs", "-DUS=2")]:
        if scope in ("all", target):
            flags = [flag, "-D__KERNEL__"] if target == "driver" else [flag]
            rows.append(dict(directory=str(Path.cwd()), file="src/unit.c",
                             arguments=["cc", *flags, "-c", "src/unit.c"]))
            targets.append(target)
    commands = [dict(target=t, entry=row) for t, row in zip(targets, rows, strict=True)]
    Path(output).write_text(json.dumps(dict(scope=scope, commands=commands)))
    Path(log).write_text(scope)

import sys
compile_commands(*sys.argv[1:])
"""


class CompositeBuild(ManagedProject):
    def setUp(self):
        super().setUp()
        settings = self.root / "settings"
        self.select_compilation_tools()
        project = settings / "project.json"
        doc = json.loads(project.read_text())
        doc["targets"]["programs"] = "userspace"
        del doc["ops"]["commands"]["kbuild_check"]
        project.write_text(json.dumps(doc))
        self.config = settings / "cppcheck/config.json"
        config = json.loads(self.config.read_text())
        user = profile("program", "src", "programs")
        user["build"]["source_inventory"] = "target"
        config["profiles"].append(user)
        config["enabled"].remove("unusedFunction")
        self.config.write_text(json.dumps(config))
        self.script = settings / "project_ops.py"
        self.script.write_text(EXPORTER)
        (self.root / "src/unit.c").write_text("""
#if defined(KS) == defined(US)
#error Expected exactly one build configuration
#endif
int main(void) { return 0; }
""")
        (self.root / "src/inactive.c").write_text("#error Wrong architecture\n")
        subprocess.run(["git", "add", "src"], cwd=self.root, check=True)
        self.manifest = self.root / "export.json"
        self.args = ("--compile-commands", self.database, "--compile-manifest", self.manifest)

    def export(self, scope="all"):
        response = subprocess.run(
            [sys.executable, "-B", KIT / "osa-k", "project", "compile-commands", "--root", self.root,
             "--config-dir", "settings", "--scope", scope, "--output", self.database, "--format", "json"],
            cwd=KIT, env=self.env, check=True, capture_output=True, timeout=30)
        self.manifest.write_bytes(response.stdout)
        return json.loads(response.stdout)

    @requires_cppcheck("gcc", "clang", "clang-tidy")
    def test_reuse_preserves_gcc_parameters_in_the_export_and_analysis_evidence(self):
        params = ["--param", "asan-stack=1", "--param=asan-globals=1"]
        self.script.write_text(EXPORTER.replace('["cc", *flags,', f'["gcc", *flags, *{params!r},'))
        self.export()
        database = self.database.read_bytes()
        rows = json.loads(database)
        for row in rows:
            self.assertEqual(row["arguments"][-5:-2], params)
        self.script.write_text("raise AssertionError('unexpected build')\n")
        run = self.logs / "reports/run-parameters"
        self.invoke("all", *self.args, "--run-dir", run, "--require-coverage")
        self.assertEqual(self.database.read_bytes(), database)
        artifacts = run / "reports/cppcheck/artifacts"
        profiles = json.loads((artifacts / "cppcheck.json").read_bytes())["profiles"]
        self.assertTrue(profiles)
        for batch in profiles:
            self.assertTrue(batch["compiler_contexts"])
            for context in batch["compiler_contexts"]:
                self.assertEqual(context["command"], ["gcc", *params])
        for tool in ("csa", "clang-tidy"):
            path, = (run / "reports" / tool / "artifacts" / tool).glob(f"run-*/{tool}.json")
            results = json.loads(path.read_bytes())["results"]
            self.assertEqual(len(results), len(rows))
            for result in results:
                self.assertEqual(result["original"], rows[result["command_index"]]["arguments"])
                self.assertEqual([r["arguments"] for r in result["removed"]
                                  if r["reason"] == "GCC sanitizer instrumentation"],
                                 [params[:2], params[2:]])

    def commit_project(self):
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.org",
                        "commit", "-qm", "Initial"], cwd=self.root, check=True)
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()

    def require_driver(self, paths):
        manifest = self.root / "settings/project.json"
        data = json.loads(manifest.read_bytes())
        context = dict(metadata={}, environment={}, required_sources={"driver": paths})
        data["ops"]["commands"]["build_context"] = dict(
            command=[sys.executable, "context.py"], required_source_targets=["driver"])
        (self.root / "context.py").write_text(f"print({json.dumps(context)!r})\n")
        manifest.write_text(json.dumps(data))

    def probe(self, tool, *args, status=0):
        result = subprocess.run(
            [sys.executable, "-B", KIT / "osa-k", "project", "probe", "--root", self.root,
             "--config-dir", "settings", "--analyzer", tool, *args],
            env=self.env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout)
        return result.stdout

    def test_single_target_with_required_sources_needs_a_manifest_for_full_scans(self):
        self.require_driver(["src/unit.c"])
        project = self.root / "settings/project.json"
        data = json.loads(project.read_bytes())
        del data["targets"]["programs"]
        project.write_text(json.dumps(data))
        bare = ("--compile-commands", self.database)
        for operation in (self.probe, self.invoke):
            with self.subTest(operation=operation.__name__):
                output = operation("csa", *bare, status=2)
                self.assertIn("Required sources need --compile-manifest", output)
        self.executable("clang", 'import sys; assert sys.argv[1:] == ["--version"]; print("fixture 1")')
        self.probe("csa", *bare, "--scope", "driver")
        self.assertFalse((self.root / "calls").exists())

    def test_required_alias_is_resolved_once_at_export(self):
        alias = self.root / "src/alias.c"
        alias.symlink_to("unit.c")
        self.require_driver(["src/alias.c"])
        self.script.write_text(EXPORTER.replace("src/unit.c", "src/alias.c"))
        export = self.export()
        self.assertEqual(export["producer"]["required_sources"], {"driver": ["src/unit.c"]})
        alias.unlink()
        self.assertEqual(verify_commands(self.database, self.manifest, "sample", "all"), export)
        alias.symlink_to("unit.c")
        self.require_driver(["src/unit.c", "src/alias.c"])
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            self.export()
        self.assertIn(b"Duplicate required source for driver", failed.exception.stderr)

    def test_required_source_replaced_during_export_uses_the_new_file(self):
        generated = self.root / "src/generated.c"
        self.require_driver(["src/generated.c"])
        exporter = EXPORTER.replace("    rows, targets = [], []", """
    generated = Path("src/generated.c")
    generated.unlink()
    generated.write_text("int generated;")
    rows, targets = [], []""")
        generated.symlink_to("unit.c")
        self.script.write_text(exporter)
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            self.export()
        self.assertIn(b"Missing required sources for driver: src/generated.c", failed.exception.stderr)

        generated.unlink()
        generated.symlink_to("unit.c")
        self.script.write_text(exporter.replace("src/unit.c", "src/generated.c"))
        export = self.export()
        self.assertEqual(export["producer"]["required_sources"], {"driver": ["src/generated.c"]})
        generated.unlink()
        self.assertEqual(verify_commands(self.database, self.manifest, "sample", "all"), export)

    @unittest.skipUnless(shutil.which("clang-tidy"), "clang-tidy absent")
    def test_shared_export_records_the_alias_created_by_the_build(self):
        self.require_driver(["src/generated.c"])
        self.script.write_text(EXPORTER.replace("    rows, targets = [], []", """
    Path("src/generated.c").symlink_to("unit.c")
    rows, targets = [], []"""))
        run = self.logs / "generated"
        self.invoke("clang-tidy", "--run-dir", run)
        (self.root / "src/generated.c").unlink()
        record, sources, _, _ = saved_report(run)
        self.assertEqual(record["project_info"]["required_sources"], {"driver": ["src/unit.c"]})
        self.assertEqual(sources["coverage"]["completed"], 4)

    @requires_cppcheck("gcc")
    def test_probe_requires_selected_sources_in_the_right_target(self):
        self.require_driver(["src/unit.c"])
        other = self.root / "src/core/other.c"
        other.parent.mkdir()
        other.write_text("int other;")
        self.script.write_text(EXPORTER.replace("commands = [dict(target=t, entry=row)", """
    rows.append(dict(directory=str(Path.cwd()), file="src/core/other.c",
                     arguments=["cc", "-D__KERNEL__", "-c", "src/core/other.c"]))
    targets.append("driver")
    commands = [dict(target=t, entry=row)"""))
        config = json.loads(self.config.read_bytes())
        config["omitted_system_headers"] = []
        config["profiles"][0]["roots"] = ["src/core"]
        self.config.write_text(json.dumps(config))
        self.export()
        message = "Missing required sources for driver: src/unit.c"
        self.assertIn(message, self.probe("cppcheck", *self.args, status=2))
        self.assertIn(message, self.invoke("cppcheck", *self.args, status=2))
        self.probe("cppcheck", *self.args, "--profile", "program")
        config["profiles"][0]["roots"] = ["src"]
        self.config.write_text(json.dumps(config))
        self.probe("cppcheck", *self.args)

    @unittest.skipUnless(shutil.which("clang-tidy"), "clang-tidy absent")
    def test_independent_inventory_survives_transport_and_offline_verification(self):
        self.require_driver(["src/unit.c"])
        export = self.export()
        self.assertEqual(export["producer"]["required_sources"], {"driver": ["src/unit.c"]})
        (self.root / "context.py").unlink()
        run = self.logs / "full"
        self.invoke("clang-tidy", *self.args, "--run-dir", run)
        moved = run.rename(self.root / "moved")
        archive = self.root / "inputs.tar.zst"
        pack(moved, archive)
        (self.root / "src/unit.c").unlink()
        self.manifest.unlink()
        self.database.unlink()
        for path in (moved, archive):
            record, sources, _, _ = saved_report(path)
            self.assertEqual(record["project_info"]["required_sources"], {"driver": ["src/unit.c"]})
            self.assertEqual(sources["coverage"]["completed"], 4)
        manifest = moved / "compilation/export.json"
        export["producer"]["required_sources"] = {"driver": []}
        manifest.write_text(json.dumps(export))
        with self.assertRaisesRegex(ValueError, "binding"):
            read_invocation(moved)

    @unittest.skipUnless(shutil.which("clang-tidy"), "clang-tidy absent")
    def test_report_inventory_must_match_the_unmodified_export(self):
        self.require_driver(["src/unit.c"])
        self.export()
        run = self.logs / "full"
        self.invoke("clang-tidy", *self.args, "--run-dir", run)
        directory = run / "reports/clang-tidy"
        report = directory / "run.json"
        data = json.loads(report.read_bytes())
        data["project_info"]["required_sources"] = {"driver": []}
        report.write_text(json.dumps(data))
        reindex(directory)
        with self.assertRaisesRegex(ValueError, "Compilation producer and analysis checkout disagree"):
            read_invocation(run)

    def test_build_omission_in_one_target_fails_before_publication(self):
        self.require_driver(["src/unit.c"])
        self.script.write_text(EXPORTER.replace('file="src/unit.c"', 'file="src/inactive.c" if target == "driver" else "src/unit.c"')
                               .replace('"src/unit.c"])', '"src/inactive.c" if target == "driver" else "src/unit.c"])'))
        before = self.database.read_bytes()
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            self.export()
        self.assertIn(b"Missing required sources for driver: src/unit.c", failed.exception.stderr)
        self.assertEqual(before, self.database.read_bytes())
        self.export("programs")

    def test_unreported_or_malformed_expectations_are_incomplete(self):
        self.require_driver([])
        self.export()
        for context in ({}, {"required_sources": {}}, {"required_sources": {"driver": ["../x.c"]}},
                        {"required_sources": {"driver": ["src/unit.c"] * 2}}):
            payload = dict(context, environment={}, metadata={})
            (self.root / "context.py").write_text(f"print({json.dumps(payload)!r})\n")
            with self.subTest(context=context), self.assertRaises(subprocess.CalledProcessError):
                self.export()

    @unittest.skipUnless(shutil.which("clang-tidy"), "clang-tidy absent")
    def test_policy_exclusion_cannot_fulfill_a_required_build_source(self):
        self.require_driver(["src/unit.c"])
        project = self.root / "settings/project.json"
        data = json.loads(project.read_bytes())
        data["exclude_files"].append(dict(glob="src/unit.c", reason="Imported file."))
        project.write_text(json.dumps(data))
        self.script.write_text(EXPORTER.replace("commands = [dict(target=t, entry=row)", """
    Path("src/extra.c").write_text("int extra;")
    rows.append(dict(directory=str(Path.cwd()), file="src/extra.c",
                     arguments=["cc", "-c", "src/extra.c"]))
    targets.append("driver")
    rows.append(rows[-1])
    targets.append("programs")
    commands = [dict(target=t, entry=row)"""))
        output = self.invoke("clang-tidy", "--run-dir", self.logs / "missing", status=2)
        self.assertIn("Missing required sources for driver: src/unit.c", output)

    def test_git_trace_does_not_change_revision_or_clean_status(self):
        commit = self.commit_project()
        self.env.update(GIT_TRACE="1", GIT_TRACE_PERFORMANCE="1", GIT_TRACE2_EVENT="1")
        export = self.export()
        self.assertEqual(export["producer"]["project"], dict(commit=commit, clean=True))
        self.assertEqual(verify_commands(self.database, self.manifest, "sample", "all"), export)

    def test_global_trace2_targets_do_not_override_disabled_tracing(self):
        config = self.root / "trace2.config"
        config.write_text("[trace2]\nnormalTarget = 1\neventTarget = 1\nperfTarget = 1\n")
        commit = self.commit_project()
        self.env.update(GIT_CONFIG_GLOBAL=str(config), GIT_TRACE2="0", GIT_TRACE2_EVENT="0", GIT_TRACE2_PERF="0")
        self.assertEqual(self.export()["producer"]["project"], dict(commit=commit, clean=True))

    def test_git_status_warning_prevents_clean_export_even_with_tracing(self):
        self.warn_on_git_status()
        commit = self.commit_project()
        self.env["GIT_TRACE"] = "1"
        self.assertEqual(self.export()["producer"]["project"], dict(commit=commit, clean=False))

    def test_git_preferences_cannot_hide_untracked_build_inputs(self):
        commit = self.commit_project()
        subprocess.run(["git", "config", "status.showUntrackedFiles", "no"], cwd=self.root, check=True)
        (self.root / "src/local.h").touch()
        self.assertEqual(self.export()["producer"]["project"], dict(commit=commit, clean=False))

    def test_invalid_revision_cannot_replace_the_database(self):
        previous = self.database.read_bytes()
        self.executable("git", f"""
            import os, sys
            if sys.argv[-2:] == ["rev-parse", "HEAD"]:
                print("bad revision")
            else:
                os.execv({shutil.which("git")!r}, sys.argv)
        """)
        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.export()
        self.assertIn(b"Invalid producer revision", error.exception.stderr)
        self.assertEqual(self.database.read_bytes(), previous)

    def test_producer_configuration_and_revision_are_bound_to_the_checkout(self):
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.org",
                        "commit", "-qm", "Initial"], cwd=self.root, check=True)
        data = self.export()
        record = data["producer"]
        self.assertEqual(data["sources"], ["src/unit.c"] * 4)
        self.assertTrue(record["project"]["commit"])
        self.assertFalse(record["project"]["clean"])
        registration = self.root / "settings/project.json"
        original = registration.read_bytes()
        registration.write_bytes(original + b"\n")
        with self.assertRaisesRegex(ValueError, "configuration mismatch"):
            bind(discover(self.root, config_dir="settings"), self.database, manifest=self.manifest)
        registration.write_bytes(original)
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.org",
                        "commit", "--allow-empty", "-qm", "Changed"], cwd=self.root, check=True)
        with self.assertRaisesRegex(ValueError, "revision mismatch"):
            bind(discover(self.root, config_dir="settings"), self.database, manifest=self.manifest)

    def test_incomplete_or_unbound_actions_leave_the_last_database_untouched(self):
        original = self.database.read_bytes()
        for change in ('dict(scope="driver", commands=commands)', 'dict(scope=scope, commands=[])',
                       'dict(scope=scope, commands=[dict(entry=rows[0])])', 'dict(scope=scope, commands=rows)'):
            with self.subTest(change=change):
                self.script.write_text(EXPORTER.replace("dict(scope=scope, commands=commands)", change))
                with self.assertRaises(subprocess.CalledProcessError):
                    self.export()
                self.assertEqual(self.database.read_bytes(), original)

    def test_external_manifest_is_bound_to_the_project_and_exact_database_bytes(self):
        data = self.export()
        project = discover(self.root, config_dir="settings")
        for field, value in (("schema_version", 99), ("state", "started"), ("project", "different"),
                             ("build_log", None), ("build_log", "relative.log"),
                             ("targets", {"driver": "userspace", "programs": "kernel"}),
                             ("command_targets", ["programs"] * 4), ("scope", "driver"),
                             ("kernel_commands", 1), ("total_commands", 4.0), ("unique_sources", True)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.manifest.write_text(json.dumps(data | {field: value}))
                bind(project, self.database, manifest=self.manifest)
        self.manifest.write_text(json.dumps(data))
        self.database.write_bytes(self.database.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "sha256"):
            bind(project, self.database, manifest=self.manifest)

    def test_swapping_targets_changes_evidence_even_with_identical_command_bytes_and_counts(self):
        manifest = self.export()
        project = discover(self.root, config_dir="settings")
        original, changed = {}, {}
        bind(project, self.database, manifest=self.manifest, evidence=original)
        manifest["command_targets"].reverse()
        self.manifest.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "binding"):
            bind(project, self.database, manifest=self.manifest)
        manifest["binding_sha256"] = binding_digest(manifest)
        self.manifest.write_text(json.dumps(manifest))
        bind(project, self.database, manifest=self.manifest, evidence=changed)
        self.assertEqual(original["database/all"], changed["database/all"])
        self.assertNotEqual(original["command_targets/all"], changed["command_targets/all"])

    def test_external_commands_need_a_manifest_for_multiple_targets(self):
        self.script.write_text("raise AssertionError('unexpected build')\n")
        for tool in ("cppcheck", "csa", "clang-tidy"):
            output = self.invoke(tool, "--compile-commands", self.database, status=2)
            self.assertIn("require --compile-manifest", output)
        self.assertIn("requires --compile-commands",
                      self.invoke("cppcheck", "--compile-manifest", self.database, status=2))

    @unittest.skipUnless(shutil.which("clang") and shutil.which("clang-tidy"), "Clang tools absent")
    def test_explicit_clang_scope_selects_only_its_actions(self):
        for tool in ("csa", "clang-tidy"):
            self.invoke(tool, "--scope", "driver")
        self.assertEqual((self.root / "calls").read_text(), "driver\ndriver\n")
        for scope in ("all", "programs"):
            self.export(scope)
            for tool in ("csa", "clang-tidy"):
                self.invoke(tool, "--scope", "programs", *self.args)
        for tool in ("csa", "clang-tidy"):
            reports = list(self.logs.glob(f"reports/run-*/reports/{tool}/run.json"))
            self.assertEqual(len(reports), 3)
            for report in reports:
                run = json.loads(report.read_text())
                self.assertEqual(run["coverage"]["completed"], 2)
                path, = report.parent.glob(f"artifacts/{tool}/run-*/{tool}.json")
                rows = json.loads(path.read_text())["results"]
                self.assertEqual({row["target"] for row in rows}, {run["selection"]["scope"]})
                self.assertFalse(audit(tool, report.parents[2])["full"])
                del run["selection"]["scope"]
                report.write_text(json.dumps(run))
                with self.assertRaisesRegex(ValueError, "checksum"):
                    audit(tool, report.parents[2])
            self.invoke(tool, *self.args, status=2)
            self.invoke(tool, "--scope", "programs", "--compile-commands", self.database,
                        "--compile-manifest", self.manifest)
        self.invoke("all", "--scope", "driver", status=2)
        self.invoke("csa", "--scope", "unknown", status=2)

    @unittest.skipUnless(shutil.which("clang") and shutil.which("clang-tidy"), "Clang tools absent")
    def test_other_target_is_distinct_from_a_missing_command(self):
        (self.root / "src/user.c").write_text("int user;\n")
        subprocess.run(["git", "add", "src/user.c"], cwd=self.root, check=True)
        self.script.write_text(EXPORTER.replace('    commands = [dict(target=', '''
    rows.append(dict(directory=str(Path.cwd()), file="src/user.c", arguments=["cc", "-c", "src/user.c"]))
    targets.append("programs")
    commands = [dict(target='''))
        self.export()
        for tool in ("csa", "clang-tidy"):
            self.invoke(tool, "--scope", "driver", *self.args)
            folder, = self.logs.glob(f"reports/run-*/reports/{tool}/artifacts")
            path, = folder.glob(f"{tool}/run-*/{tool}.json")
            record = json.loads(path.read_bytes())
            self.assertEqual(record["other_targets"], [str(self.root / "src/user.c")])
            self.assertEqual(record["unconfigured"], [str(self.root / "src/inactive.c")])
            inventory = json.loads((folder.parent / "sources.json").read_bytes())
            self.assertEqual(inventory["excluded"], ["src/inactive.c", "src/user.c"])
            self.assertEqual(inventory["completed"], ["src/unit.c"])
            self.assertEqual(inventory["coverage"]["completed"], 2)

    def test_target_specific_manifest_cannot_supply_a_different_target(self):
        self.export("driver")
        project = discover(self.root, config_dir="settings")
        commands, _ = bind(project, self.database, manifest=self.manifest, scope="driver")
        self.assertEqual([cmd.target for cmd in commands], ["driver", "driver"])
        for scope in ("programs", "all"):
            with self.assertRaisesRegex(ValueError, "cannot supply"):
                bind(project, self.database, manifest=self.manifest, scope=scope)

    @unittest.skipUnless(shutil.which("clang-tidy"), "clang-tidy is absent")
    def test_tidy_groups_one_location_without_losing_compiler_actions(self):
        (self.root / "src/unit.c").write_text("int main(void) { return sizeof(sizeof(1)); }\n")
        self.invoke("clang-tidy", status=1)
        directory, = self.logs.glob("reports/run-*/reports/clang-tidy")
        data = json.loads(zstd.decompress((directory / "findings.json.zst").read_bytes()))
        self.assertEqual(data["native_counts"]["total"], 4 * data["counts"]["total"])
        for row in data["findings"]:
            actions = [item["action"] for item in row["occurrences"]]
            self.assertEqual([a["command_index"] for a in actions], [0, 1, 2, 3])
            self.assertEqual([a["target"] for a in actions], ["driver", "programs"] * 2)

    @requires_cppcheck("clang", "clang-tidy", "cc")
    def test_shared_and_reused_exports_keep_every_action_in_its_own_context(self):
        index = self.logs / "reports/run-shared/result.json"
        self.invoke("all", "--jobs", "2", "--audit", "--run-dir", index.parent, "--require-coverage")
        result = json.loads(index.read_bytes())
        self.assertEqual(result["status"], 0)
        self.assertEqual([entry["analyzer"] for entry in result["reports"]], ["csa", "clang-tidy", "cppcheck"])
        for record in result["reports"]:
            self.assertTrue((index.parent / record["directory"] / "audit.json").is_file())
        manifest, = self.logs.glob("reports/run-*/compilation/export.json")
        data = json.loads(manifest.read_text())
        self.assertEqual((data["unique_sources"], data["kernel_commands"], data["userspace_commands"]),
                         (1, 2, 2))
        self.assertEqual((self.root / "calls").read_text(), "all\n")
        self.assertEqual(Path(data["build_log"]).read_text(), "all")
        self.export()
        self.script.write_text("raise AssertionError('unexpected build')\n")
        self.invoke("all", *self.args)
        bindings = set()
        for tool in ("csa", "clang-tidy", "cppcheck"):
            reports = list(self.logs.glob(f"reports/run-*/reports/{tool}/run.json"))
            self.assertEqual(len(reports), 2)
            for report in reports:
                run = json.loads(report.read_text())
                self.assertEqual(run["outcome"], "clean")
                self.assertEqual((run["coverage"]["completed"], run["coverage"]["selected"]), (4, 4))
                self.assertIn(run["compilation"]["manifest"], (str(manifest), str(self.manifest)))
                command = [KIT / "osa-k", "report", "verify", "--run", report.parents[2], "--require-full",
                           "--compile-manifest", run["compilation"]["manifest"]]
                subprocess.run(command, cwd=self.root, env=self.env, check=True, capture_output=True)
                artifacts = report.parent / "artifacts"
                inventory = json.loads((report.parent / "sources.json").read_bytes())
                self.assertEqual(inventory["selected"], ["src/unit.c"])
                self.assertEqual(inventory["completed"], ["src/unit.c"])
                self.assertEqual(inventory["excluded"], ["src/inactive.c"])
                self.assertEqual(inventory["coverage"], run["coverage"])
                digests = inventory["input_sha256"]
                self.assertEqual(digests["database/all"], data["sha256"])
                bindings.add(digests["command_targets/all"])
                if tool == "cppcheck":
                    self.assert_profiles(artifacts / "cppcheck.json")
                else:
                    path, = artifacts.glob(f"{tool}/run-*/{tool}.json")
                    rows = json.loads(path.read_text())["results"]
                    self.assertEqual([row["command_index"] for row in rows], list(range(4)))
                    self.assertEqual([row["target"] for row in rows], data["command_targets"])
                    self.assertEqual([row["kind"] for row in rows], ["kernel", "userspace"] * 2)
        self.assertEqual(len(bindings), 1)
        original = self.manifest.read_bytes()
        changed = json.loads(original)
        changed["command_targets"].reverse()
        self.manifest.write_text(json.dumps(changed))
        invalid = subprocess.run([*command[:-1], self.manifest], cwd=self.root, env=self.env, capture_output=True)
        self.assertEqual(invalid.returncode, 2)
        self.assertIn(b"compilation export", invalid.stderr)
        self.manifest.write_bytes(original)
        self.database.write_bytes(self.database.read_bytes() + b" ")
        self.invoke("all", *self.args, status=2)
        for tool in ("csa", "clang-tidy", "cppcheck"):
            runs = [json.loads(p.read_bytes()) for p in self.logs.glob(f"reports/run-*/reports/{tool}/run.json")]
            bad, = [run for run in runs if run["status"] == 2]
            self.assertIn("sha256", str(bad["failures"]))

    def assert_profiles(self, path):
        rows = json.loads(path.read_text())["profiles"]
        self.assertEqual([(r["build_target"], r["command_indices"]) for r in rows],
                         [("driver", [0]), ("driver", [2]), ("programs", [1]), ("programs", [3])])
        for row, flag in zip(rows, ("-DKS=1", "-DKS=2", "-DUS=1", "-DUS=2"), strict=True):
            action, = json.loads(zstd.decompress((Path(row["directory"]) / "adapted.json.zst").read_bytes()))
            self.assertIn(flag, action["arguments"])
            self.assertEqual(row["not_in_project"], [str(self.root / "src/inactive.c")])

    @requires_cppcheck("cc")
    def test_combined_export_and_strict_profile_inventory(self):
        self.invoke("cppcheck")
        self.assertEqual((self.root / "calls").read_text(), "all\n")
        config = json.loads(self.config.read_text())
        del config["profiles"][1]["build"]["source_inventory"]
        self.config.write_text(json.dumps(config))
        output = self.invoke("cppcheck", "--profile", "program", status=2)
        self.assertIn("omits configured sources", output)
