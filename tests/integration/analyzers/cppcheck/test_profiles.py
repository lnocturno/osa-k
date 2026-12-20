"""Exercise cppcheck profiles in an isolated checkout."""

import json
import shutil

from tests.requirements import requires_cppcheck
from .fixture import DRIVER, CppcheckCase


class CppcheckProfilesTest(CppcheckCase):
    def test_forced_include_depends_on_project_file(self):
        path = self.isolated_settings() / "cppcheck/config.json"
        config = json.loads(path.read_text())
        model = path.with_name("api.h")
        model.write_text("#define API_VERSION 1\n")
        config["models"] = [dict(name="api", path=str(model.relative_to(self.root)), reason="Model the API.")]
        config["profiles"][0]["build"]["forced_include"] = dict(model="api", when_exists="src/api.h")
        path.write_text(json.dumps(config))
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                if enabled:
                    (self.root / "src/api.h").touch()
                self.calls.unlink(missing_ok=True)
                result = self.run_driver(DRIVER, self.source)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                args = json.loads(self.calls.read_text())
                self.assertEqual([arg for arg in args if arg.startswith("--include=")],
                                 [f"--include={model}"] if enabled else [])

    def test_full_scan_checks_userspace_with_separate_models_and_caches(self):
        sources, _, _ = self.userspace_sources()
        result = self.run_driver(DRIVER)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(len(calls), 3)
        module, = self.adapted(0)
        self.assertEqual(module["file"], str(self.source))
        self.assertIn("-D__KERNEL__", module["arguments"])
        self.assertIn(str(self.root / "src/include"), module["arguments"])
        for index, (source, arguments) in enumerate(zip(sources, calls[1:], strict=True), 1):
            entry, = self.adapted(index)
            self.assertEqual(entry["file"], str(source))
            self.assertIn("--library=gnu,posix", arguments)
            self.assertIn("-U__KERNEL__", arguments)
            self.assertIn(str(self.root / "userspace/include"), entry["arguments"])
            self.assertIn(str(self.root / "src/include/uapi"), entry["arguments"])
            self.assertIn("/usr/include/example", entry["arguments"])
            self.assertNotIn("--suppress=*:/usr/include/*", arguments)
            self.assertNotIn("--suppress=*:/usr/local/include/*", arguments)
            self.assertNotIn(str(self.root / "src/include"), entry["arguments"])
        caches = [next(arg for arg in args if arg.startswith("--cppcheck-build-dir="))
                  for args in calls]
        self.assertEqual(len(set(caches)), 3)

    def test_failed_combined_export_never_starts_analyzer(self):
        self.userspace_sources()
        ops = self.isolated_settings() / "project_ops.py"
        ops.write_text("raise ValueError('module unavailable')")
        result = self.run_driver(DRIVER)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("module unavailable", result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())

    def test_selected_userspace_headers_recheck_consumers_once(self):
        _, header, uapi = self.userspace_sources()
        for path, count in ((header, 2), (uapi, 3)):
            with self.subTest(path=path):
                self.calls.unlink(missing_ok=True)
                result = self.run_driver(DRIVER, path)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
                self.assertEqual(len(calls), count)
                self.assertTrue(all(args[-1].startswith("--project=") for args in calls))

    def test_explicit_profile_cannot_skip_a_source_owned_by_another_profile(self):
        sources, _, _ = self.userspace_sources()
        result = self.run_driver(DRIVER, "--profile=module", sources[0])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No Cppcheck inputs for profile module", result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())

    def test_userspace_root_does_not_need_a_redundant_prefix(self):
        self.userspace_sources()
        result = self.run_driver(DRIVER, "userspace/reader/main.c")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)

    def test_selected_userspace_source_checks_only_its_program(self):
        sources, _, _ = self.userspace_sources()
        sources[0].write_text("int main(void) { return 1; }\n")
        result = self.run_driver(DRIVER, sources[0])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(len(calls), 1)
        self.assertEqual([row["file"] for row in self.adapted()], [str(sources[0])])

    def test_excluded_trees_do_not_reenable_any_cppcheck_profile(self):
        self.userspace_sources()
        for name in ("userspace/extra/helper.test.c", "userspace/extra/loader.c", "userspace/extra/shared.h",
                     "userspace/examples/demo.c", "test/fixture.c", "scripts/fixture.c",
                     "build/fixture.c", "src/generated.mod.c"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("int fixture(void);\n")
            self.git("add", name)
            result = self.run_driver(DRIVER, path)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())

    def test_profile_failures_do_not_skip_remaining_programs_or_reports(self):
        self.userspace_sources()
        result = self.run_driver(
            DRIVER, env=dict(self.env, FIXTURE_STATUS="3"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(len(self.calls.read_text().splitlines()), 3)
        self.calls.unlink()
        result = self.run_driver(
            DRIVER, env=dict(self.env, FIXTURE_REPORT="No critical errors encountered.\nYes  fixture checker report\n"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = (self.root / ".osa-k/cppcheck_checkers.log").read_text()
        self.assertEqual(report.count("fixture checker report"), 3)

    @requires_cppcheck()
    def test_real_cppcheck_detects_changed_shared_userspace_header(self):
        sources, header, _ = self.userspace_sources()
        header.write_text("static inline int get_value(void) { return 0; }\n")
        for source in sources:
            source.write_text('#include "shared.h"\nint main(void) { return get_value(); }\n')
        self.git("add", "userspace")
        self.git("commit", "-q", "-m", "add header consumers")
        binary = shutil.which("cppcheck")
        self.cppcheck(f"import os, sys\nos.execv({binary!r}, [{binary!r}, *sys.argv[1:]])\n")
        result = self.run_driver(DRIVER, header)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        header.write_text("static inline int get_value(void) { return *(int *)0; }\n")
        result = self.run_driver(DRIVER, header)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[nullPointer]", result.stdout + result.stderr)
        log = (self.root / ".osa-k/cppcheck.log").read_text()
        for source in sources:
            self.assertIn(str(source), log)
        self.assertNotIn(str(self.source), log)

    def test_missing_native_input_cannot_pass_with_a_nonempty_checker_report(self):
        self.init_repository()
        second = self.source.with_name("other.c")
        second.write_text("int other(void) { return 1; }\n")
        self.git("add", "src")
        result = self.run_driver(DRIVER, env=dict(
            self.env, FIXTURE_MISSING_INPUT=str(second)))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        summary = json.loads((self.root / ".osa-k/cppcheck.json").read_text())
        module = summary["profiles"][0]
        self.assertIn(str(second), module["selected_sources"])
        self.assertNotIn(str(second), module["checked_sources"])
        self.assertTrue(module["failures"])

    def test_full_userspace_scan_enables_unused_functions(self):
        self.userspace_sources()
        result = self.run_driver(DRIVER)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = list(map(json.loads, self.calls.read_text().splitlines()))
        self.assertEqual(len(calls), 3)
        for arguments in calls:
            enabled = next(arg for arg in arguments if arg.startswith("--enable="))
            self.assertIn("unusedFunction", enabled)
            self.assertIn("--inline-suppr", arguments)
            self.assertFalse(any(arg.startswith("--suppress=unusedFunction") for arg in arguments))

    def test_summary_matches_printed_findings(self):
        diagnostic = f"{self.source}:1: warning: actual finding [uninitvar]\n"
        env = dict(self.env, FIXTURE_DIAGNOSTIC=diagnostic)
        local = self.run_driver(DRIVER, self.source, env=env)
        path = self.root / ".osa-k/cppcheck.summary.log"
        text = path.read_text()
        self.assertIn(text, local.stdout)
        self.assertEqual(local.returncode, 1)
        self.assertIn(diagnostic, self.read_log())

    def test_one_userspace_pass_can_span_distinct_source_roots(self):
        sources, _, _ = self.userspace_sources()
        path = self.isolated_settings() / "cppcheck/config.json"
        config = json.loads(path.read_text())
        module, reader, writer = config["profiles"]
        reader["roots"].extend(writer["roots"])
        config["profiles"] = [module, reader]
        path.write_text(json.dumps(config))
        result = self.run_driver(DRIVER)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.calls.read_text().splitlines()), 2)
        self.assertCountEqual([row["file"] for row in self.adapted()], list(map(str, sources)))
