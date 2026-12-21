"""Exercise cppcheck database in an isolated checkout."""

import contextlib
import io
import json
import os
from pathlib import Path
from unittest.mock import patch

from osa_k.execution.selection import Selection
from osa_k.execution import runner
from osa_k.project import discover

from tests.requirements import requires_cppcheck
from .fixture import DRIVER, CppcheckCase


class CppcheckDatabaseTest(CppcheckCase):
    def setUp(self):
        super().setUp()
        settings = self.isolated_settings()
        path = settings / "cppcheck/config.json"
        policy = json.loads(path.read_text())
        policy["profiles"] = [row for row in policy["profiles"] if row["name"] == "module"]
        path.write_text(json.dumps(policy))
        manifest = settings / "project.json"
        doc = json.loads(manifest.read_text())
        doc["targets"] = {"driver": "kernel"}
        manifest.write_text(json.dumps(doc))

    def test_single_file_progress_may_be_absent_but_must_finish_when_present(self):
        for counters, status in (([], 0), ([0], 2), ([0, 1], 0), ([1, 0], 2)):
            with self.subTest(counters=counters):
                progress = "\n".join(f"{n}/1 files checked {100 * n}% done" for n in counters)
                result = self.run_driver(DRIVER, self.source, env=dict(self.env, FIXTURE_PROGRESS=progress))
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                self.assertIn(f"Commands completed {int(status == 0)}/1", result.stdout)

    def test_repeated_source_with_incompatible_abis_stops_before_first_batch(self):
        database = Path(self.project(self.source, self.source))
        rows = json.loads(database.read_bytes())
        for row, flag in zip(rows, ("-fsigned-char", "-funsigned-char"), strict=True):
            row["arguments"].insert(1, flag)
        database.write_text(json.dumps(rows))
        result = self.run_driver(DRIVER, "--compile-commands", database)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Mixed compiler ABIs", result.stdout)
        self.assertIn("Commands completed 0/2", result.stdout)
        self.assertFalse(self.calls.exists())

    def test_only_active_forced_model_is_inventoried_outside_project_suffixes(self):
        settings = self.isolated_settings()
        manifest = settings / "project.json"
        project = json.loads(manifest.read_bytes())
        project["source_suffixes"] = [".c"]
        manifest.write_text(json.dumps(project))
        path = settings / "cppcheck/config.json"
        config = json.loads(path.read_bytes())
        model = path.with_name("api.h")
        model.write_text("/* cppcheck-suppress missingIncludeSystem ; Model API. */\nint api;\n")
        name = model.relative_to(self.root).as_posix()
        config["models"] = [dict(name="api", path=name, reason="Model the API.")]
        config["profiles"][0]["build"]["forced_include"] = dict(model="api", when_exists="src/api.h")
        path.write_text(json.dumps(config))
        result = self.run_driver(DRIVER, self.source)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.calls.unlink()
        (self.root / "src/api.h").touch()
        result = self.run_driver(DRIVER, self.source)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("cannot suppress analysis integrity diagnostic missingIncludeSystem", result.stdout)
        self.assertFalse(self.calls.exists())
        model.write_text(model.read_text().replace("missingIncludeSystem", "variableScope"))
        result = self.run_driver(DRIVER, self.source)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        entry, = json.loads((self.root / ".osa-k/cppcheck.json").read_bytes())["inline_exceptions"]
        self.assertEqual(entry["file"], name)
        self.assertTrue(entry["selected_by_policy"])

    def test_ignored_compiler_input_cannot_hide_a_protected_diagnostic(self):
        generated = self.source.with_name("generated.c")
        (self.root / ".gitignore").write_text("generated.c\n")
        generated.write_text("/* cppcheck-suppress missingIncludeSystem ; fixture */\n"
                             "#include <fixture_unavailable.h>\n")
        result = self.run_driver(DRIVER, generated, "--compile-commands", self.project(generated))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("cannot suppress analysis integrity diagnostic missingIncludeSystem", result.stdout)
        self.assertFalse(self.calls.exists())

    def test_only_retained_forced_headers_can_block_a_batch(self):
        kernel = self.root / "kernel/include"
        (kernel / "linux").mkdir(parents=True)
        (kernel / "generated").mkdir()
        (kernel / "generated/autoconf.h").write_text("#define CONFIG_TEST 1\n")
        (self.root / ".gitignore").write_text("generated.h\n")
        generated = self.source.with_name("generated.h")
        generated.write_text("#define API 1\n")
        invalid = "/* cppcheck-suppress missingIncludeSystem ; fixture */\nint value;\n"
        (kernel / "linux/kconfig.h").write_text(invalid)
        database = Path(self.project())
        command, = json.loads(database.read_bytes())
        command["arguments"][1:1] = ["-include", "kernel/include/linux/kconfig.h", "-include", str(generated)]
        database.write_text(json.dumps([command]))
        result = self.run_driver(DRIVER, "--compile-commands", database)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.calls.unlink()
        generated.write_text(invalid)
        result = self.run_driver(DRIVER, "--compile-commands", database)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("cannot suppress analysis integrity diagnostic missingIncludeSystem", result.stdout)
        self.assertFalse(self.calls.exists())

    def test_managed_run_uses_the_database_recorded_for_a_profile(self):
        database = self.project()
        (self.isolated_settings() / "project_ops.py").write_text("raise AssertionError()\n")
        output = io.StringIO()
        with patch.dict(os.environ, self.env), contextlib.redirect_stdout(output):
            status = runner.run_checks(discover(self.root), ["cppcheck"], Selection(profile="module"),
                                       database=Path(database))
        self.assertEqual(status, 0, output.getvalue())
        manifest, = (self.root / ".osa-k/reports").glob("run-*/reports/cppcheck/run.json")
        data = json.loads(manifest.read_text())
        self.assertEqual(data["compilation"]["database"], database)
        selected, = json.loads(Path(str(self.calls) + ".projects").read_text())
        self.assertEqual(selected["file"], str(self.source))

    def test_project_selection_and_unused_function_scope(self):
        project = self.project()
        for source in (None, "src/core/sample.c"):
            with self.subTest(source=source):
                result = self.run_driver(DRIVER, "--compile-commands", project, *((source,) if source else ()))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                arguments = json.loads(self.calls.read_text().splitlines()[-1])
                projects = Path(str(self.calls) + ".projects").read_text().splitlines()
                adapted = json.loads(projects[-1])
                self.assertEqual(adapted[0]["file"], str(self.source))
                self.assertIn("-DFIXTURE_BUILD=1", adapted[0]["arguments"])
                self.assertNotIn("--force", arguments)
                self.assertNotIn("--quiet", arguments)
                self.assertIn("--error-exitcode=3", arguments)
                self.assertNotIn(str(self.root / "src/include"), adapted[0]["arguments"])
                self.assertNotIn("-I/usr/include", arguments)
                enabled = next(arg for arg in arguments if arg.startswith("--enable="))
                self.assertEqual("unusedFunction" in enabled, source is None)
                if source:
                    self.assertEqual([entry["file"] for entry in adapted], [str(self.source)])

    def test_unused_function_follows_policy_and_profile_boundaries(self):
        header = self.source.with_suffix(".h")
        header.write_text("int square(int);\n")
        database = self.project(self.source, self.source)
        config = self.isolated_settings() / "cppcheck/config.json"
        policy = json.loads(config.read_bytes())
        ordinary = ["warning", "missingInclude"]
        requested = ["warning", "unusedFunction", "missingInclude"]
        for categories, target, first in (
            (requested, (), requested),
            (requested, (header,), requested),
            (requested, (self.source,), ordinary),
            (ordinary, (), ordinary),
        ):
            with self.subTest(categories=categories, target=target):
                policy["enabled"] = categories
                config.write_text(json.dumps(policy))
                self.calls.unlink(missing_ok=True)
                result = self.run_driver(DRIVER, "--compile-commands", database, *target)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
                enabled = [arg.removeprefix("--enable=").split(",")
                           for call in calls for arg in call if arg.startswith("--enable=")]
                self.assertEqual(enabled, [first, ordinary])

    def test_no_export_operation_requires_an_explicit_database(self):
        path = self.isolated_settings() / "project.json"
        doc = json.loads(path.read_text())
        del doc["ops"]
        path.write_text(json.dumps(doc))
        result = self.run_driver(DRIVER, self.source)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("--compile-commands", result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())

    def test_selected_file_requires_a_valid_compiler_action(self):
        path = Path(self.project())
        entry, = json.loads(path.read_text())
        for data, error in (([], "Empty or invalid compilation database"),
                            ([dict(entry, file="src/other.c")], "no selected inputs"),
                            ([dict(entry, arguments=["cc"])], "exactly one compiler input"),
                            ([dict(entry, arguments=[])], "Invalid compiler action"),
                            ([dict(entry, arguments=["cc", "-include"])], "operand"),
                            ([dict(entry, arguments=["cc", "-imacros", "flags.h", "-c", str(self.source)])], "-imacros")):
            with self.subTest(data=data):
                path.write_text(json.dumps(data))
                result = self.run_driver(DRIVER, self.source, "--compile-commands", path)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(error, result.stdout + result.stderr)
                self.assertFalse(self.calls.exists())

    def test_each_configuration_requires_a_separate_native_announcement(self):
        path = Path(self.project())
        row, = json.loads(path.read_text())
        second = dict(row, arguments=[*row["arguments"], "-DSECOND=1"])
        path.write_text(json.dumps([row, second]))
        result = self.run_driver(DRIVER, self.source, "--compile-commands", path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.calls.read_text().splitlines()), 2)
        self.assertNotIn("-DSECOND=1", self.adapted(0)[0]["arguments"])
        self.assertIn("-DSECOND=1", self.adapted(1)[0]["arguments"])

    def test_missing_project_or_source_fails_without_invoking_analyzer(self):
        for project, source in (("missing.json", "src/core/sample.c"),
                                (self.project(), "src/core/missing.c")):
            with self.subTest(project=project, source=source):
                result = self.run_driver(DRIVER, source, "--compile-commands", project)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertFalse(self.calls.exists())

    def test_selected_source_keeps_included_header_diagnostics(self):
        diagnostic = "src/include/header.h:7: error: header finding [nullPointer]"
        result = self.run_driver(DRIVER, "src/core/sample.c",
                                  env=dict(self.env, FIXTURE_DIAGNOSTIC=diagnostic))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(diagnostic, self.read_log())

    def test_full_scan_checks_project_once_with_multiple_headers(self):
        headers = [self.source.with_name(name) for name in ("first.h", "second.h")]
        for header in headers:
            header.write_text("/* Original header. */\n")
        self.init_repository()
        for header in headers:
            header.write_text("/* Changed header. */\n")
        result = self.run_driver(DRIVER, "--compile-commands", self.project())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(len(calls), 1)
        self.assertFalse(any(arg.startswith("--file-filter=") for arg in calls[0]))

    @requires_cppcheck()
    def test_real_diagnostics_fail_full_and_selected(self):
        self.init_repository()
        env = dict(self.env, PATH=os.environ["PATH"])
        cases = (("int main(void) { return *(int *)0; }\n", "nullPointer"),
                 ("#error Missing build configuration\n", "preprocessorErrorDirective"))
        for code, diagnostic in cases:
            self.source.write_text(code)
            for script, args in ((DRIVER, ()),
                                 (DRIVER, ("src/core/sample.c",))):
                with self.subTest(diagnostic=diagnostic, script=script, args=args):
                    result = self.run_driver(script, *args, env=env)
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn(f"[{diagnostic}]", result.stdout + result.stderr)
                    self.assertNotIn("No issues found", result.stdout + result.stderr)

    @requires_cppcheck()
    def test_real_project_uses_build_flags_and_checks_unchanged_header_consumer(self):
        header = self.source.with_name("size.h")
        header.write_text("#define COUNT 2\n")
        self.source.write_text('#include "size.h"\n#ifndef FIXTURE_BUILD\n#error Missing flags\n'
                               '#endif\nint main(void) { const int values[COUNT] = {0}; '
                               'return values[1]; }\n')
        env = dict(self.env, PATH=os.environ["PATH"])
        database = self.project()
        result = self.run_driver(DRIVER, "--compile-commands", database, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.run_driver(DRIVER, "--compile-commands", database, "src/core/sample.c", env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.init_repository()
        header.write_text("#define COUNT 1\n")
        result = self.run_driver(DRIVER, "--compile-commands", database, env=env)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[arrayIndexOutOfBounds]", result.stdout + result.stderr)

    @requires_cppcheck()
    def test_real_project_excludes_vendor_sources_headers_and_generated_code(self):
        vendor = self.root / "src/vendor"
        vendor.mkdir()
        header = vendor / "vendor.h"
        header.write_text("static inline int vendor_bug(void) { return *(int *)0; }\n")
        vendor_source = vendor / "vendor.c"
        vendor_source.write_text("int vendor_source_bug(void) { return *(int *)0; }\n")
        generated = self.source.with_suffix(".mod.c")
        generated.write_text("int generated_bug(void) { return *(int *)0; }\n")
        external = self.root / "kernel.c"
        external.write_text("int kernel_bug(void) { return *(int *)0; }\n")
        self.source.write_text('#include "../vendor/vendor.h"\n'
                               'int main(void) { return vendor_bug(); }\n')
        env = dict(self.env, PATH=os.environ["PATH"])
        database = self.project(self.source, vendor_source, generated, external)
        manifest = self.isolated_settings() / "project.json"
        project = json.loads(manifest.read_text())
        for selector in (dict(path="src/vendor"), dict(glob="**/vendor")):
            with self.subTest(selector=selector):
                project["exclude_directories"] = [dict(selector, unless_env="INCLUDE_VENDOR=1", reason="Imported")]
                manifest.write_text(json.dumps(project))
                result = self.run_driver(DRIVER, "--compile-commands", database, env=env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.run_driver(DRIVER, "--compile-commands", database, env=dict(env, INCLUDE_VENDOR="1"))
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(self.read_log(), r"vendor.h:1:\d+: error:")
        self.assertRegex(self.read_log(), r"vendor.c:1:\d+: error:")
        self.assertNotIn("sample.mod.c", self.read_log())
        self.assertNotIn("kernel.c", self.read_log())

    @requires_cppcheck()
    def test_literal_exclusions_cannot_silence_nested_source_findings(self):
        source = self.root / "src/core/deep/unit.c"
        source.parent.mkdir()
        source.write_text("int main(void) { return *(int *)0; }\n")
        env = dict(self.env, PATH=os.environ["PATH"])
        database = self.project(source)
        result = self.run_driver(DRIVER, "--compile-commands", database, env=env)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertRegex(self.read_log(), r"unit\.c:1:\d+: error: .* \[nullPointer\]")
        for directory in ("src/*", "src/c?re", str(self.root / "src/*/../core")):
            with self.subTest(directory=directory):
                result = self.run_driver(DRIVER, "--compile-commands", database, env=dict(env, SAMPLE_EXCLUDE_DIRS=directory))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("expected a literal directory", result.stderr)

    @requires_cppcheck()
    def test_recursive_exclusion_covers_untracked_headers_outside_source_roots(self):
        manifest = self.isolated_settings() / "project.json"
        project = json.loads(manifest.read_text())
        project["exclude_directories"] = [dict(glob="**/vendor", reason="Imported")]
        manifest.write_text(json.dumps(project))
        env = dict(self.env, PATH=os.environ["PATH"])
        database = self.project()
        for directory, excluded in (("vendor", True), ("out/sdk/vendor", True), ("out/sdk/notvendor", False)):
            with self.subTest(directory=directory):
                header = self.root / directory / "sub/api.h"
                header.parent.mkdir(parents=True)
                header.write_text("static inline int bug(void) { return *(int *)0; }\n")
                self.source.write_text(f'#include "../../{directory}/sub/api.h"\nint main(void) {{ return bug(); }}\n')
                result = self.run_driver(DRIVER, "--compile-commands", database, env=env)
                self.assertEqual(result.returncode, 0 if excluded else 1, result.stdout + result.stderr)
                self.assertRegex(self.read_log(), r"api.h:1:\d+: error:")
