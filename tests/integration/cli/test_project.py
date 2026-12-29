"""Exercise the public project commands with separate result and diagnostic streams."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from jsonschema import Draft202012Validator

from tests.fixtures.managed import ManagedProject
from tests.fixtures.project import KIT, forbid_execution
from tests.requirements import requires_cppcheck


class ProjectCommands(ManagedProject):
    def setUp(self):
        super().setUp()
        self.settings = self.root / "settings"
        self.script = self.settings / "project_ops.py"
        self.manifest = self.settings / "project.json"

    def enable_programs(self):
        doc = json.loads(self.manifest.read_text())
        doc["targets"]["programs"] = "userspace"
        self.manifest.write_text(json.dumps(doc))

    def command(self, *args, config="settings", status=0):
        proc = subprocess.run(
            [sys.executable, "-B", KIT / "osa-k", "project", *args,
             "--root", self.root, "--config-dir", config],
            cwd=self.root.parent, env=self.env, text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(proc.returncode, status, proc.stderr)
        if status:
            self.assertEqual(proc.stdout, "")
        return proc

    def result(self, action, *args, **kwargs):
        proc = self.command(action, "--format", "json", *args, **kwargs)
        result = json.loads(proc.stdout)
        name = "project-validation" if action == "validate" else action
        schema = json.loads((KIT / f"schemas/{name}.schema.json").read_text())
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(result)
        return result, proc.stderr

    def test_validate_only_configured_tools_without_ops(self):
        directory = self.root / "external"
        shutil.copytree(KIT / "examples/source/scripts/analyzers", directory)
        args = ("validate", "--check-ops", "--project", "example-source")
        data, _ = self.result(*args, config=directory)
        self.assertEqual(data["project"], "example-source")
        self.assertEqual(data["analyzers"], ["checkpatch", "coccicheck"])
        self.assertEqual(data["ops"], {"implements": [], "deferred": [], "checked": False})
        self.assertEqual(data["targets"], {})
        self.assertEqual(data["compile_scopes"], [])
        self.assertEqual(set(data["capabilities"]), set(data["analyzers"]))
        self.assertEqual(self.command(*args, config=directory).stdout,
                         "example-source: valid configuration for checkpatch, coccicheck\n")
        self.command("compile-commands", "--format", "json", "--output", self.database,
                     config=directory, status=2)

    def test_plan_exposes_native_limits_and_only_explicit_rule_selection(self):
        self.env["cocci"] = "stray.cocci"
        config = json.loads(self.manifest.read_text())
        config["build_variables"] = ["MODE", "CC"]
        self.manifest.write_text(json.dumps(config))
        forbid_execution(self.script)
        self.assertEqual(self.result("validate")[0]["build_variables"], ["MODE", "CC"])
        selection = ("--analyzer", "coccicheck")

        def plan(*args):
            data = json.loads(self.command("plan", "--format", "json", *args).stdout)
            schema = json.loads((KIT / "schemas/project-plan.schema.json").read_bytes())
            Draft202012Validator(schema).validate(data)
            return data["checks"]

        checks = plan(*selection, "--analyzer", "checkpatch")
        self.assertEqual(checks["checkpatch"]["description"], "Coding style")
        self.assertIn("Coccinelle", checks["coccicheck"]["description"])
        self.assertEqual(checks["checkpatch"]["max_jobs"], 1)
        self.assertIsNone(checks["coccicheck"]["max_jobs"])
        self.assertEqual(checks["coccicheck"]["selection"], {"mode": "full"})
        self.assertEqual(plan(*selection, "--rule", "one.cocci")["coccicheck"]["selection"],
                         {"mode": "rule", "rule": "one.cocci"})
        self.command("plan", "--analyzer", "checkpatch", "--rule", "one.cocci", status=2)
        self.command("plan", *selection, "--rule", "", status=2)

    def test_static_validation_and_command_checks(self):
        self.enable_programs()
        called = forbid_execution(self.script)
        static, _ = self.result("validate", "--project", "sample")
        self.assertFalse(called.exists())
        self.assertEqual(static["targets"], {"driver": "kernel", "programs": "userspace"})
        self.assertEqual(static["compile_scopes"], ["all", "driver", "programs"])
        self.assertEqual(static["ops"], {"deferred": [], "checked": False,
                                        "implements": ["kbuild_check", "compile_commands"]})
        tools = static["capabilities"]
        self.assertEqual(set(tools), set(static["analyzers"]))
        self.assertEqual({name for name, spec in tools.items() if spec["family"] == "compilation"},
                         {"csa", "clang-tidy", "cppcheck"})
        self.assertEqual({name for name, spec in tools.items() if spec["family"] == "kbuild"}, {"sparse", "smatch"})
        self.assertEqual(tools["checkpatch"]["coverage_units"], ["file", "patch"])
        for name in ("csa", "clang-tidy"):
            self.assertIn("scope", tools[name]["selectors"])
        self.assertIn("profile", tools["cppcheck"]["selectors"])
        checked, stderr = self.result("validate", "--check-ops")
        self.assertEqual(stderr, "")
        self.assertFalse(called.exists())
        static["ops"]["checked"] = True
        self.assertEqual(checked, static)
        config = json.loads(self.manifest.read_text())
        config["ops"]["commands"]["kbuild_check"]["command"][0] = "./missing"
        self.manifest.write_text(json.dumps(config))
        self.command("validate", "--format", "json", "--check-ops", status=2)
        error = self.command("validate", "--check-ops", status=2)
        self.assertIn("osa-k: ProjectOps.kbuild_check:", error.stderr)

    def test_build_context_supplies_operation_on_a_private_path(self):
        config = json.loads(self.manifest.read_text())
        commands = config["ops"]["commands"]
        sdk = self.root / "sdk"
        sdk.mkdir()
        program = sdk / "fixture-export"
        program.write_text(f"#!{sys.executable}\n" + self.script.read_text())
        program.chmod(0o755)
        context = self.root / "context.py"
        context.write_text("raise AssertionError('unexpected build')\n")
        commands["build_context"] = {"command": [sys.executable, str(context)]}
        commands["compile_commands"]["command"] = ["fixture-export", "{scope}", "{output}", "{log}"]
        commands.pop("kbuild_check")
        self.manifest.write_text(json.dumps(config))
        self.select_compilation_tools()
        data, _ = self.result("validate", "--check-ops")
        self.assertFalse(data["ops"]["checked"])
        self.assertEqual(data["ops"]["deferred"], ["compile_commands"])
        self.executable("clang", "import sys; assert sys.argv[1:] == ['--version']; print('fixture 1')")
        probe = self.command("probe", "--analyzer", "csa", "--format", "json")
        self.assertIn("operation/compile_commands", json.loads(probe.stdout)["analyzers"]["csa"]["deferred"])
        payload = json.dumps(dict(environment={"PATH": str(sdk) + os.pathsep + self.env["PATH"]}, metadata={}))
        context.write_text(f"print({payload!r})\n")
        result, _ = self.result("compile-commands", "--output", self.database)
        self.assertEqual(result["total_commands"], 1)

    def test_export_scopes_and_environment(self):
        self.enable_programs()
        source = self.root / "userspace/reader/main.c"
        source.touch()
        subprocess.run(["git", "add", "userspace"], cwd=self.root, check=True)
        config = json.loads(self.manifest.read_text())
        config["ops"]["commands"]["build_context"] = {"command": [sys.executable, "context.py"]}
        self.manifest.write_text(json.dumps(config))
        self.env.update(SAMPLE_FLAGS="test", BUILD_JOBS="11")
        (self.root / "context.py").write_text("""
import os, json, sys
assert os.environ["BUILD_JOBS"] == "3"
print("context diagnostic", file=sys.stderr)
print(json.dumps({"metadata": {}, "environment": {"FLAGS": os.environ["SAMPLE_FLAGS"], "BUILD_JOBS": "1"}}))
""")
        self.script.write_text(self.script.read_text() + """
import os
assert os.environ["BUILD_JOBS"] == "3" and os.environ["FLAGS"] == "test"
print("build diagnostic")
""")
        path = self.root / "out directory/commands.json"
        for scope, kernel, userspace in (("driver", 1, 0), ("programs", 0, 1), ("all", 1, 1)):
            with self.subTest(scope=scope):
                data, stderr = self.result("compile-commands", "--scope", scope, "--project", "sample",
                                           "--jobs", "3", "--output", path.relative_to(self.root.parent))
                self.assertIn("context diagnostic", stderr)
                self.assertIn("build diagnostic", stderr)
                log = Path(data["build_log"])
                self.assertEqual(log.parent.parent, self.logs / "compilation")
                self.assertEqual(log.read_text(), f"Exported {scope}\n")
                self.assertIn(f"Compilation export log: {log}\n", stderr)
                self.assertRegex(data.pop("binding_sha256"), "^[a-f0-9]{64}$")
                self.assertEqual(data.pop("producer")["metadata"], {})
                self.assertEqual(data.pop("sources"), ["src/unit.c"] * kernel + ["userspace/reader/main.c"] * userspace)
                self.assertEqual(data, dict(schema_version=1, project="sample", state="complete",
                                            scope=scope, database=str(path), build_log=str(log),
                                            total_commands=kernel + userspace,
                                            targets={"driver": "kernel", "programs": "userspace"},
                                            command_targets=["driver"] * kernel + ["programs"] * userspace,
                                            unique_sources=kernel + userspace, kernel_commands=kernel,
                                            userspace_commands=userspace, sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        self.assertFalse((self.logs / "reports").exists())

    def test_build_log_preserves_all_bytes_and_replaces_previous_run(self):
        log = self.root / "job logs/build.log"
        args = ("compile-commands", "--output", self.database, "--build-log", log.relative_to(self.root.parent))
        diagnostics = b"  CC unit.c\r\nunit.c:1: warning: \xff\n  LD unit.o\n"
        self.script.write_text(self.script.read_text() + f"""
print("worker diagnostic")
Path(sys.argv[3]).write_bytes({diagnostics!r})
""")
        data, stderr = self.result(*args)
        self.assertEqual(data["build_log"], str(log))
        self.assertIn("worker diagnostic", stderr)
        self.assertEqual(log.read_bytes(), diagnostics)
        log.write_text("stale\n")
        self.assertIn("exported 1 commands", self.command(*args).stdout)
        self.assertEqual(log.read_bytes(), diagnostics)

    def test_failed_build_retains_only_current_diagnostics(self):
        log = self.root / "build.log"
        previous = self.database.read_bytes()
        args = ("compile-commands", "--output", self.database, "--build-log", log, "--format", "json")
        self.script.write_text("""
from pathlib import Path

import sys
Path(sys.argv[3]).write_bytes(b"partial output")
raise RuntimeError("build failed")
""")
        log.write_text("stale\n")
        self.assertIn("build failed", self.command(*args, status=2).stderr)
        self.assertEqual(log.read_bytes(), b"partial output")
        self.assertEqual(self.database.read_bytes(), previous)

        for operation in ("compile_commands", "build_context"):
            with self.subTest(operation=operation):
                if operation == "build_context":
                    config = json.loads(self.manifest.read_text())
                    config["ops"]["commands"][operation] = {"command": [sys.executable, str(self.script)]}
                    self.manifest.write_text(json.dumps(config))
                log.write_text("stale\n")
                self.script.write_text('raise RuntimeError("early failure")\n')
                self.assertIn("early failure", self.command(*args, status=2).stderr)
                self.assertFalse(log.exists())
                self.assertEqual(self.database.read_bytes(), previous)

    def test_log_publication_failure_preserves_database(self):
        previous = self.database.read_bytes()
        self.script.write_text(self.script.read_text() + '\nPath("blocked.log").mkdir()\n')
        self.command("compile-commands", "--format", "json", "--output", self.database,
                     "--build-log", self.root / "blocked.log", status=2)
        self.assertEqual(self.database.read_bytes(), previous)
        self.assertFalse(list(self.root.glob(".osa-k-*")))

    def test_export_normalizes_only_transparent_launchers_before_binding(self):
        self.script.write_text(self.script.read_text() + """
import os
import shlex
output = Path(sys.argv[2])
data = json.loads(output.read_text())
row = data["commands"][0]["entry"]
argv = shlex.split(os.environ["PREFIX"]) + row["arguments"]
row["arguments"] = argv
second = dict(row, command=shlex.join(argv))
del second["arguments"]
data["commands"].append(dict(target="driver", entry=second))
output.write_text(json.dumps(data))
""")
        self.env["PREFIX"] = "/bin/env /opt/ccache sccache"
        args = ("compile-commands", "--output", self.database)
        result, _ = self.result(*args)
        data = self.database.read_bytes()
        first, second = json.loads(data)
        self.assertEqual(first, second)
        self.assertEqual(first["arguments"][:2], ["cc", "-std=c17"])
        self.assertNotIn("command", first)
        self.assertEqual(result["command_targets"], ["driver", "driver"])
        self.assertEqual(result["sha256"], hashlib.sha256(data).hexdigest())
        for prefix in ("env CC=gcc", "env BUILD-MODE=fast", "ccache --config", "env sccache -o", "cc -MT @opts"):
            with self.subTest(prefix=prefix):
                self.env["PREFIX"] = prefix
                self.command(*args, status=2)
                self.assertEqual(self.database.read_bytes(), data)

    def test_repeated_commands_have_independent_targets_even_for_identical_rows(self):
        self.enable_programs()
        self.script.write_text(self.script.read_text() + """
scope, output, log = sys.argv[1:]
data = json.loads(Path(output).read_text())
entry, = data["commands"]
data["commands"].append(dict(entry, target="programs" if scope == "all" else "driver"))
Path(output).write_text(json.dumps(data))
""")
        args = ("compile-commands", "--output", self.database)
        data, _ = self.result(*args, "--scope", "driver")
        self.assertEqual((data["total_commands"], data["unique_sources"]), (2, 1))
        self.assertEqual((data["kernel_commands"], data["userspace_commands"]), (2, 0))
        data, _ = self.result(*args)
        self.assertEqual(data["scope"], "all")
        self.assertEqual((data["total_commands"], data["unique_sources"]), (2, 1))
        self.assertEqual((data["kernel_commands"], data["userspace_commands"]), (1, 1))
        self.assertEqual(data["command_targets"], ["driver", "programs"])
        self.assertIn("exported 2 commands", self.command(*args).stdout)

    def test_partial_target_inventory_cannot_be_published_as_a_combined_build(self):
        self.enable_programs()
        error = self.command("compile-commands", "--output", self.database, "--format", "json", status=2)
        self.assertIn("command_targets", error.stderr)

    def test_invalid_requests_do_not_load_project_code(self):
        called = forbid_execution(self.script)
        args = ("compile-commands", "--output", self.database)
        for command in (args + ("--check-ops",), args + ("--jobs", "0"), args + ("--scope", "module"),
                        args + ("--project", "wrong"), ("compile-commands",),
                        ("validate", "--output", self.database), ("validate", "--build-log", self.database)):
            with self.subTest(command=command):
                self.command(*command, "--format", "json", status=2)
        link = self.root / "link"
        link.symlink_to(self.database)
        fifo = self.root / "fifo"
        os.mkfifo(fifo)
        previous = self.database.read_bytes()
        for output in (link, self.root / "missing/../link", self.root, fifo, "", str(self.root / "missing") + "/"):
            self.command("compile-commands", "--output", output, "--format", "json", status=2)
            self.command(*args, "--build-log", output, "--format", "json", status=2)
        self.assertTrue(link.is_symlink())
        alias = self.root / "alias"
        alias.symlink_to(self.root)
        hardlink = self.root / "hardlink"
        hardlink.hardlink_to(self.database)
        for log in (self.database, alias / self.database.name, hardlink):
            self.command(*args, "--build-log", log, "--format", "json", status=2)
            self.assertEqual(self.database.read_bytes(), previous)
            self.assertTrue(log.samefile(self.database))
        config = json.loads(self.manifest.read_text())
        del config["ops"]["commands"]["compile_commands"]
        self.manifest.write_text(json.dumps(config))
        self.assertIn("ProjectOps.compile_commands", self.command(*args, "--format", "json", status=2).stderr)
        self.assertFalse(called.exists())

    def test_failed_or_partial_export_never_publishes_a_database(self):
        script = self.script.read_text()
        log = self.root / "build.log"
        args = ("compile-commands", "--format", "json", "--output", self.database, "--build-log", log)
        previous = self.database.read_bytes()
        for change, message, has_log in (
            ('raise RuntimeError("build failed")', "build failed", True),
            ('data["state"] = "partial"', "ordered compiler actions", True),
            ('data["scope"] = "driver"', "ordered compiler actions", True),
            ('output.unlink()', "Missing regular", True),
            ('log.unlink()', "Missing regular", False),
            ('log.unlink(); log.symlink_to(output)', "Missing regular", False),
            ('output.unlink(); output.symlink_to(log)', "Missing regular", True),
            ('data["commands"] = []', "Empty or invalid", True),
            ('item["target"] = "other"', "command_targets", True),
            ('item["target"] = True', "command_targets", True),
            ('del item["target"]', "target and entry", True),
            ('item["entry"]["arguments"][-2] = "-E"', "Unsupported compiler action", True),
        ):
            with self.subTest(change=change):
                log.write_text("stale\n")
                self.script.write_text(script + f"""
output, log = map(Path, sys.argv[2:])
data = json.loads(output.read_text())
item, = data["commands"]
{change}
if output.is_file() and not output.is_symlink():
    output.write_text(json.dumps(data))
""")
                self.assertIn(message, self.command(*args, status=2).stderr)
                self.assertEqual(self.database.read_bytes(), previous)
                if has_log:
                    self.assertEqual(log.read_text(), "Exported all\n")
                else:
                    self.assertFalse(log.exists())
        self.assertFalse(list(self.root.glob(".osa-k-*")))

    @requires_cppcheck("clang", "clang-tidy", "cc")
    def test_independent_runs_use_the_published_database_without_project_ops(self):
        (self.root / "src/unit.c").write_text("int main(void) { return 0; }\n")
        log = self.root / "producer.log"
        data, _ = self.result("compile-commands", "--output", self.database, "--build-log", log)
        manifest = self.root / "export.json"
        manifest.write_text(json.dumps(data))
        log.unlink()  # Consumers need the validated manifest and database only.
        self.script.write_text("raise AssertionError('unexpected build')\n")
        for tool in ("csa", "clang-tidy", "cppcheck"):
            with self.subTest(tool=tool):
                self.invoke(tool, "--compile-commands", data["database"], "--compile-manifest", manifest)
                record, = self.logs.glob(f"reports/run-*/reports/{tool}/run.json")
                run = json.loads(record.read_text())
                self.assertEqual(run["outcome"], "clean")
                self.assertEqual(run["compilation"]["origin"], "supplied")
                self.assertEqual(run["coverage"]["completed"], data["total_commands"])
        self.assertFalse((self.logs / "compilation").exists())
