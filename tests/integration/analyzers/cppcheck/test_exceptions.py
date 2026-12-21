"""Exercise cppcheck exceptions in an isolated checkout."""

import json
import os
import subprocess

from osa_k.reporting.invocation import read_invocation
from tests.fixtures.project import KIT
from tests.requirements import requires_cppcheck
from .fixture import DRIVER, CppcheckCase


class CppcheckExceptionsTest(CppcheckCase):
    def external_git_environment(self):
        metadata = self.root / "metadata"
        (self.root / ".git").rename(metadata)
        return dict(self.env, GIT_DIR=str(metadata), GIT_WORK_TREE=str(self.root),
                    GIT_INDEX_FILE=str(metadata / "index"))

    def test_audit_counts_models_and_ignored_headers_once_for_selected_commands(self):
        sources, _, _ = self.userspace_sources()
        settings = self.isolated_settings()
        config = settings / "cppcheck/config.json"
        policy = json.loads(config.read_text())
        model = config.with_name("api.h")
        model.write_text("/* cppcheck-suppress variableScope ; Model API. */\nint api;\n")
        model_name = model.relative_to(self.root).as_posix()
        policy["models"] = [dict(name="api", path=model_name, reason="Model the API.")]
        reader = next(row for row in policy["profiles"] if row["name"] == "reader")
        reader["build"]["forced_include"] = dict(model="api", when_exists="src/absent.h")
        config.write_text(json.dumps(policy))

        (self.root / ".gitignore").write_text("generated.h\n")
        commands = []
        for source in sources:
            header = source.with_name("generated.h")
            header.write_text("/* cppcheck-suppress variableScope ; Generated API. */\nint cursor;\n")
            entry = dict(directory=str(source.parent), file=source.name,
                         arguments=["cc", "-include", header.name, "-include", str(model), "-c", source.name])
            commands.append(dict(target="programs", entry=entry))
        export = json.dumps(dict(scope="programs", commands=commands))
        (settings / "project_ops.py").write_text(
            "from pathlib import Path\nimport sys\n"
            f"Path(sys.argv[2]).write_text({export!r})\n"
            "Path(sys.argv[3]).write_text(sys.argv[1])\n")
        env = self.external_git_environment()
        run = self.root / "run"
        result = subprocess.run(
            [KIT / "osa-k", "run", DRIVER, "--profile", "reader", "--run-dir", run],
            cwd=self.root, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        _, reports, manifest = read_invocation(run)
        self.assertEqual(manifest["command_targets"], ["programs", "programs"])
        _, inputs, _, policy = reports[DRIVER]
        self.assertEqual(inputs["completed"], ["userspace/reader/main.c"])
        entries = policy["inline_exceptions"]
        self.assertCountEqual([(entry["file"], entry["model"]) for entry in entries],
                              [(model_name, True), ("userspace/reader/generated.h", False)])
        adapted, = self.adapted()
        for entry in entries:
            self.assertIn(str(self.root / entry["file"]), adapted["arguments"])
        result = subprocess.run(
            [KIT / "osa-k", "policy", "audit", DRIVER, "--run", run, "--format", "json"],
            cwd=self.root, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["native_declarations"],
                         [dict(entry, state="unobservable", matches=None, applied=None) for entry in entries])

    @requires_cppcheck()
    def test_callback_and_unannotated_void_size_findings_block(self):
        source = """
int read_value(int *value) { return *value; }
int (*callback)(int *) = read_value;
int main(void)
{
    int value = 1;
    void *address = &value;
    return callback(&value) + sizeof(*address);
}
"""
        env = dict(self.env, PATH=os.environ["PATH"])
        self.source.write_text(source)
        result = self.run_driver(DRIVER, "src/core/sample.c", env=env)
        self.assertEqual(result.returncode, 1, result.stderr)
        for identifier in ("constParameterCallback", "sizeofDereferencedVoidPointer"):
            self.assertIn(f"[{identifier}]", self.read_log())
        report = json.loads((self.root / ".osa-k/cppcheck.json").read_text())
        self.assertEqual(report["findings"], 2)
        self.assertEqual(report["advisories"], 0)
        self.source.write_text(source.replace("return callback(&value)",
                                              "return *(int *)0 + callback(&value)"))
        result = self.run_driver(DRIVER, "src/core/sample.c", env=env)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("[nullPointer]", self.read_log())

    @requires_cppcheck()
    def test_void_pointer_arithmetic_remains_blocking(self):
        self.source.write_text("void *next(void *buffer) { return buffer + 1; }\n")
        result = self.run_driver(DRIVER, self.source,
                                  env=dict(self.env, PATH=os.environ["PATH"]))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[arithOperationsOnVoidPointer]", self.read_log())

    @requires_cppcheck()
    def test_unused_functions_block_every_profile_without_a_source_exception(self):
        sources, _, _ = self.userspace_sources()
        source = "int retained_api(void) { return 7; }\nint main(void) { return 0; }\n"
        for path in (self.source, *sources):
            path.write_text(source)
        env = dict(self.env, PATH=os.environ["PATH"])
        for profile in ("module", "reader", "writer"):
            with self.subTest(profile=profile):
                result = self.run_driver(DRIVER, f"--profile={profile}", env=env)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("[unusedFunction]", self.read_log())
                self.assertNotIn("passed with advisories", result.stderr)

        config = self.isolated_settings() / "cppcheck/config.json"
        policy = json.loads(config.read_bytes())
        policy["enabled"].remove("unusedFunction")
        config.write_text(json.dumps(policy))
        result = self.run_driver(DRIVER, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("[unusedFunction]", self.read_log())

    def test_shared_headers_do_not_grant_unused_function_advice(self):
        self.userspace_sources()
        for name, expected in (("src/include/uapi/sample.h", 1),
                               ("userspace/include/util.h", 1), ("userspace/include/format.h", 1),
                               ("userspace/include/other.h", 1), ("src/core/internal.h", 1),
                               ("userspace/reader/main.c", 1)):
            with self.subTest(name=name):
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                diagnostic = f"{path}:1: style: unused helper [unusedFunction]"
                result = self.run_driver(DRIVER, "--profile=reader",
                    env=dict(self.env, FIXTURE_DIAGNOSTIC=diagnostic))
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertIn(diagnostic, self.read_log())

    @requires_cppcheck()
    def test_unused_function_source_exception_does_not_cover_the_next_function(self):
        self.source.write_text(
            "/* cppcheck-suppress unusedFunction ; Reserved debug entry point. */\n"
            "int debug_entry(void) { return 7; }\n"
            "int unreviewed_entry(void) { return 8; }\n"
            "int main(void) { return 0; }\n")
        result = self.run_driver(DRIVER, "--profile=module",
            env=dict(self.env, PATH=os.environ["PATH"]))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        log = self.read_log()
        self.assertIn("The function 'unreviewed_entry' is never used", log)
        self.assertNotIn("The function 'debug_entry' is never used", log)

    def test_unmatched_advice_requires_valid_id_and_exact_declared_site(self):
        self.source.write_text("\n"
                               "/* cppcheck-suppress constParameterPointer ; A project-specific callback contract. */\n"
                               "int sample(int *arg) { return *arg; }\n")
        message = "information: Unmatched suppression: constParameterPointer [unmatchedSuppression]"
        for location, expected in ((2, 0), (3, 0), (4, 1)):
            with self.subTest(location=location):
                diagnostic = f"{self.source}:{location}: {message}"
                result = self.run_driver(DRIVER, self.source,
                    env=dict(self.env, FIXTURE_DIAGNOSTIC=diagnostic))
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertIn(diagnostic, self.read_log())
        policy_file = self.isolated_settings() / "cppcheck/config.json"
        policy = json.loads(policy_file.read_text())
        policy["unmatched_inline_advice"]["enabled"] = False
        policy_file.write_text(json.dumps(policy))
        result = self.run_driver(DRIVER, self.source, env=dict(
            self.env, FIXTURE_DIAGNOSTIC=f"{self.source}:3: {message}"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.source.write_text(self.source.read_text().replace("constParameterPointer", "typoId"))
        result = self.run_driver(DRIVER, self.source)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Unknown inline Cppcheck diagnostic IDs: typoId",
                      result.stdout + result.stderr)

    def test_native_unmatched_status_requires_complete_analysis_and_no_tool_failure(self):
        self.source.write_text("\n"
                               "/* cppcheck-suppress constParameterPointer ; A project-specific callback contract. */\n"
                               "int sample(int *arg) { return *arg; }\n")
        notice = (f"{self.source}:3: information: Unmatched suppression: "
                  "constParameterPointer [unmatchedSuppression]")
        cases = (
            (3, notice, {}, 0),
            (1, notice, {}, 2),
            (7, notice, {}, 2),
            (3, notice, {"FIXTURE_MISSING_INPUT": str(self.source)}, 2),
            (3, notice, {"FIXTURE_REPORT": "There were critical errors"}, 2),
            (3, notice + "\ncppcheck: error: worker failed", {}, 2),
            (3, notice + f"\n{self.source}:4: error: invalid syntax [syntaxError]", {}, 2),
            (3, notice + f"\n{self.source}:4: error: null access [nullPointer]", {}, 1),
            (3, f"{self.source}:4: style: callback finding [constParameterCallback]", {}, 1),
        )
        for native, diagnostic, extra, expected in cases:
            with self.subTest(native=native, diagnostic=diagnostic, extra=extra):
                result = self.run_driver(DRIVER, self.source, env=dict(
                    self.env, FIXTURE_DIAGNOSTIC=diagnostic,
                    FIXTURE_DIAGNOSTIC_EXIT=str(native), **extra))
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                report = json.loads((self.root / ".osa-k/cppcheck.json").read_text())
                self.assertEqual(report["profiles"][0]["native_status"], native)
                for line in diagnostic.splitlines():
                    self.assertIn(line, self.read_log())

    def test_tracked_dependency_headers_and_aliases_need_explicit_site_advice(self):
        config = self.isolated_settings()
        manifest = config / "project.json"
        project = json.loads(manifest.read_text())
        project["diagnostic_dependencies"] = [dict(directory="vendor", reason="Imported.")]
        manifest.write_text(json.dumps(project))
        policy = config / "cppcheck/config.json"
        rules = json.loads(policy.read_text())
        imported = self.root / "vendor"
        imported.mkdir()
        header = imported / "driver.h"
        header.write_text("#include <linux/bits.h>\n")
        alias = imported / "alias.h"
        alias.symlink_to(header.name)
        untracked = imported / "other.h"
        untracked.write_text(header.read_text())
        owned = self.root / "src/core/owned.h"
        owned.write_text(header.read_text())
        imported_alias = imported / "owned.h"
        imported_alias.symlink_to("../src/core/owned.h")
        project_alias = owned.with_name("driver.h")
        project_alias.symlink_to("../../vendor/driver.h")
        excluded = self.root / "src/vendor/alias.h"
        excluded.parent.mkdir()
        excluded.symlink_to("../../vendor/driver.h")
        untracked_alias = owned.with_name("untracked.h")
        untracked_alias.symlink_to("../../vendor/driver.h")
        outside = self.root / "userspace/include/alias.h"
        outside.symlink_to("../../src/core/owned.h")
        self.git("add", "vendor/driver.h", "vendor/alias.h", "vendor/owned.h", "src/core/owned.h",
                 "src/core/driver.h", "src/vendor/alias.h", "userspace/include/alias.h")
        note = f"{header}:2: style: unused [unusedFunction]"
        both = ["src", "vendor"]
        for site, roots, status in (
            (header, ["src"], 2), (header, both, 0),
            (alias, both, 0), (untracked, both, 2),
            (imported_alias, ["src"], 2), (imported_alias, both, 0),
            (project_alias, ["src"], 2), (project_alias, ["vendor"], 2), (project_alias, both, 0),
            (excluded, both, 2), (untracked_alias, both, 2),
            (outside, ["src"], 2), (outside, both, 2),
        ):
            with self.subTest(site=site, roots=roots):
                rules["omitted_system_headers"][0]["source_roots"] = roots
                policy.write_text(json.dumps(rules))
                notice = (f"{site}:1: information: Include file: <linux/bits.h> not found. "
                          "[missingIncludeSystem]")
                result = self.run_driver(DRIVER, self.source, env=dict(
                    self.env, FIXTURE_DIAGNOSTIC=note + "\n" + notice,
                    FIXTURE_DIAGNOSTIC_EXIT="3"))
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)

    def test_tracked_header_aliases_share_one_audit_declaration(self):
        config = self.isolated_settings()
        manifest = config / "project.json"
        project = json.loads(manifest.read_bytes())
        project["diagnostic_dependencies"] = [dict(directory="vendor", reason="Imported.")]
        manifest.write_text(json.dumps(project))
        policy = config / "cppcheck/config.json"
        rules = json.loads(policy.read_bytes())
        groups = rules["omitted_system_headers"]
        vendor = self.root / "vendor"
        vendor.mkdir()
        header = vendor / "driver.h"
        header.write_text("#include <linux/bits.h>\n")
        alias = vendor / "alias.h"
        alias.symlink_to(header.name)
        owned = self.root / "src/core/owned.h"
        owned.write_text(header.read_text())
        owned_alias = owned.with_name("alias.h")
        owned_alias.symlink_to(owned.name)
        project_alias = owned.with_name("driver.h")
        project_alias.symlink_to("../../vendor/driver.h")
        self.git("add", "vendor", "src/core/owned.h", "src/core/alias.h", "src/core/driver.h")
        self.git("commit", "-qm", "track project and imported header aliases")

        def analyze(label, site):
            policy.write_text(json.dumps(rules))
            run = self.root / label
            notice = f"{site}:1: information: Include file: <linux/bits.h> not found. [missingIncludeSystem]"
            result = subprocess.run([KIT / "osa-k", "run", DRIVER, self.source, "--audit", "--run-dir", run],
                                    cwd=self.root, env=dict(self.env, FIXTURE_DIAGNOSTIC=notice),
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            _, reports, _ = read_invocation(run)
            row, = reports[DRIVER][2]["findings"]
            return row["matches"], json.loads((run / "reports/cppcheck/audit.json").read_bytes())

        for label, roots, source, link in (
            ("project", ["src"], owned, owned_alias),
            ("mixed", ["src", "vendor"], owned, owned_alias),
            ("project-to-vendor", ["src", "vendor"], header, project_alias),
            ("imported", ["vendor"], header, alias),
        ):
            with self.subTest(roots=roots, link=link):
                groups[0]["source_roots"] = roots
                direct, _ = analyze(label + "-direct", source)
                matches, audit = analyze(label + "-linked", link)
                self.assertEqual(matches, direct)
                self.assertEqual(len(matches), 1)
                self.assertEqual(audit["states"], {"applied": 1})
                self.assertEqual(audit["overlaps"], [])

        groups[0]["source_roots"] = ["vendor"]
        groups.append(dict(groups[0], reason="Independently reviewed include."))
        matches, audit = analyze("overlap", alias)
        self.assertEqual(audit["states"], {"applied": 1, "shadowed": 1})
        self.assertEqual(audit["overlaps"], [dict(ids=sorted(matches), shared_hits=1)])

    def test_unmatched_exit_accepts_only_explained_glob_advice(self):
        config = self.isolated_settings() / "cppcheck/config.json"
        policy = json.loads(config.read_bytes())
        policy["advisories"] = [dict(id="constVariable", file="src/core/*.c",
                                      profiles=["module"], reason="Test glob matching.")]
        config.write_text(json.dumps(policy))
        self.source.write_text("/* cppcheck-suppress constParameterPointer ; A callback contract. */\n"
                               "int sample(int *arg) { return *arg; }\n")
        notice = (f"{self.source}:2: information: Unmatched suppression: "
                  "constParameterPointer [unmatchedSuppression]")
        advisory = f"{self.source}:2: style: example [constVariable]"
        for text, expected in ((notice + "\n" + advisory, 0), (advisory, 2),
                               (notice + "\n" + advisory + "\nunknown output", 2)):
            result = self.run_driver(DRIVER, self.source, env=dict(
                self.env, FIXTURE_DIAGNOSTIC=text, FIXTURE_DIAGNOSTIC_EXIT="3"))
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        for pattern in ("*.c", "src/core/[s]ample.c"):
            policy["advisories"][0]["file"] = pattern
            config.write_text(json.dumps(policy))
            result = self.run_driver(DRIVER, self.source, env=dict(
                self.env, FIXTURE_DIAGNOSTIC=notice + "\n" + advisory, FIXTURE_DIAGNOSTIC_EXIT="3"))
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_invalid_native_diagnostic_catalogue_blocks_analysis(self):
        self.source.write_text("/* cppcheck-suppress constParameterPointer ; Fixture contract. */\n"
                               "int read_value(int *value) { return *value; }\n")
        for catalog in ("", "<results><errors/></results>", "malformed"):
            with self.subTest(catalog=catalog):
                result = self.run_driver(DRIVER, self.source,
                    env=dict(self.env, FIXTURE_ERRORLIST=catalog))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("diagnostic catalogue", result.stdout + result.stderr)
                self.assertFalse(self.calls.exists())

    def test_advisory_id_does_not_hide_error_severity_or_frontend_failure(self):
        policy_file = self.isolated_settings() / "cppcheck/config.json"
        policy = json.loads(policy_file.read_text())
        policy["advisories"] = [{"id": "constParameterCallback", "file": "**",
                                 "profiles": ["module"],
                                 "reason": "Exercise explicit fixture advice."}]
        policy_file.write_text(json.dumps(policy))
        for severity, identifier, status in (("style", "constParameterCallback", 0),
                                              ("error", "constParameterCallback", 1),
                                              ("error", "syntaxError", 2)):
            with self.subTest(severity=severity, identifier=identifier):
                diagnostic = f"{self.source}:1: {severity}: fixture [{identifier}]"
                result = self.run_driver(DRIVER, self.source,
                    env=dict(self.env, FIXTURE_DIAGNOSTIC=diagnostic))
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                self.assertIn(diagnostic, self.read_log())
                report = json.loads((self.root / ".osa-k/cppcheck.json").read_text())
                self.assertEqual(report["advisories"], int(status == 0))
