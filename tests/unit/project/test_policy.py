"""Exercise policy loading and source selection without invoking analyzers."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator

from tests.fixtures.project import KIT, copy_config

from osa_k.execution.selection import Selection
from osa_k.integration.scope import Scope, submodule_environment
from osa_k.reporting import policy as policy_report
from osa_k.execution.context import AnalysisContext
from osa_k.project import discover
from osa_k.policy import resolution as policies


class PolicyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="osa-k-policy-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.dict(
            os.environ, clear=True, PATH=os.environ["PATH"], HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1",
            INCLUDE_VENDOR="0", SAMPLE_EXCLUDE_DIRS="",
        ))
        subprocess.run(["git", "-C", str(self.root), "init", "-q", "--template="], check=True)
        self.policies = copy_config(self.root)

    def change(self, analyzer, **changes):
        path = self.policies / analyzer / "config.json"
        policy = json.loads(path.read_text())
        policy.update(changes)
        path.write_text(json.dumps(policy))

    def test_unsupported_warning_policy_finishes_one_check_and_preserves_the_next(self):
        from osa_k.execution import runner

        self.change("coccicheck", tool_warnings=[
            {"id": "test_rule", "pattern": "[", "reason": "Fixture."}])
        with patch.object(runner, "metadata", return_value={"project": "sample", "tool": {"binary": "/opt/sparse"}}), \
                patch.object(runner, "print_metadata"), patch.object(runner, "run") as worker, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            def publish(command, *, env, **kwargs):
                from tests.fixtures.managed import sparse_evidence
                directory = Path(command[-1]).parent
                (directory / "summary.log").write_text("completed")
                sparse_evidence(directory, 0)
                return subprocess.CompletedProcess(command, 0)

            worker.side_effect = publish
            status = runner.run_checks(discover(self.root), ["coccicheck", "sparse"], Selection())
        self.assertEqual(status, 2)
        worker.assert_called_once()
        request = json.loads(Path(worker.call_args.args[0][-1]).read_text())
        self.assertEqual(request["analyzer"], "sparse")
        reports = self.root / ".osa-k/reports"
        manifest, = reports.glob("run-*/reports/coccicheck/run.json")
        data = json.loads(manifest.read_text())
        self.assertEqual((data["outcome"], data["status"]), ("incomplete", 2))
        self.assertIn("tool_warnings", data["failures"][0]["message"])
        self.assertEqual(data["project"], "sample")

    def test_kbuild_exclusions_always_use_repository_paths(self):
        from osa_k.analyzers.sparse_smatch.coverage import select_sources

        path = self.policies / "project.json"
        common = json.loads(path.read_text())
        common["exclude_files"].append({"glob": "src/core/a.c", "reason": "Fixture."})
        path.write_text(json.dumps(common))
        source = self.root / "src/core/a.c"
        source.parent.mkdir()
        source.touch()
        other = source.with_name("b.c")
        other.touch()
        subprocess.run(["git", "add", "src"], cwd=self.root, check=True)
        for tool in ("sparse", "smatch"):
            ctx = AnalysisContext.create(discover(self.root), tool)
            self.assertEqual(select_sources(ctx, ""), ["src/core/b.c"])
            self.assertEqual(select_sources(ctx, "src/core/b.c"), ["src/core/b.c"])
            self.assertEqual(select_sources(ctx, "core/b.c"), [])
            for name in (source, "src/core/a.c"):
                with self.subTest(tool=tool, name=name):
                    self.assertEqual(ctx.scope.exclusion(self.root / name), "Fixture.")
                    self.assertEqual(select_sources(ctx, name), [])

    def test_macro_coverage_policy_is_visible_in_every_exception_report(self):
        policy = policies.resolve("coccicheck", self.root).rules
        row = {"analyzer": "coccicheck", "configured_policy": policy, "tool_setup": {},
               "effective_excluded_directories": [], "scope_environment": {},
               "inline_exceptions": []}
        reports = [policy_report.text_report([row], action) for action in ("show", "exceptions")]
        reports.append("\n".join(policy_report.policy_exception_lines(row, compact=True)))
        for text in reports:
            self.assertIn("Non-blocking macro definition errors: 1", text)
        for text in reports[:2]:
            self.assertIn(policy["macro_definition_errors"]["reason"], " ".join(text.split()))
        for invalid in ({"enabled": "true", "reason": "Wrong type."},
                        {"enabled": True, "reason": ""}):
            self.change("coccicheck", macro_definition_errors=invalid)
            with self.assertRaises(ValueError):
                policies.resolve("coccicheck", self.root)

    def test_callback_policy_requires_exact_signatures_and_registration_slots(self):
        original = policies.resolve("cppcheck", self.root).rules["callback_patterns"][0]
        for changes in ({"id": "syntaxError"}, {"file": "../*"}, {"profiles": ["unknown"]},
                        {"parameter_type": "void *"}, {"return_type": "*"},
                        {"registrations": []}, {"registration_containers": ["STEP_*"]},
                        {"registrations": [{"macro": "ROW", "arity": 2,
                                            "callback_arguments": [0]}]},
                        {"registrations": [{"macro": "ROW", "arity": 2,
                                            "callback_arguments": [3]}]}):
            with self.subTest(changes=changes):
                self.change("cppcheck", callback_patterns=[dict(original, **changes)])
                with self.assertRaises(ValueError):
                    policies.resolve("cppcheck", self.root)
        self.change("cppcheck", callback_patterns=[original, original])
        with self.assertRaises(ValueError):
            policies.resolve("cppcheck", self.root)

    def test_callback_pattern_is_visible_in_policy_exceptions_and_run_header(self):
        policy = policies.resolve("cppcheck", self.root).rules
        row = {"analyzer": "cppcheck", "configured_policy": policy, "tool_setup": {},
               "effective_excluded_directories": [], "scope_environment": {},
               "inline_exceptions": []}
        for action in ("show", "exceptions"):
            report = policy_report.text_report([row], action)
            self.assertIn("Non-blocking callback patterns: 1", report)
            for item in ("steps", "struct job *", "UNDO",
                         "Callback arguments: 1, 3"):
                self.assertIn(item, report)
            self.assertIn("conditions and other callbacks remain blocking",
                          " ".join(report.split()))
        compact = "\n".join(policy_report.policy_exception_lines(row, compact=True))
        self.assertIn("Non-blocking callback patterns: 1", compact)
        self.assertIn("constParameterCallback", compact)

    def test_cppcheck_advisories_reject_integrity_ids_and_paths_outside_repository(self):
        for identifier, filename in (("syntaxError", "**"), ("missingIncludeSystem", "**"),
                                     ("*", "**"), ("unusedFunction", "../**"),
                                     ("unusedFunction", "/tmp/**")):
            with self.subTest(identifier=identifier, filename=filename):
                self.change("cppcheck", advisories=[{
                    "id": identifier, "file": filename,
                    "profiles": ["module"], "reason": "Fixture."}])
                with self.assertRaises(ValueError):
                    policies.resolve("cppcheck", self.root)

    def test_advisories_require_one_unambiguous_selector(self):
        item = dict(id="unusedFunction", profiles=["reader"], reason="SDK")
        for extra in ({}, dict(file="src/*", dependency_header="sdk/api.h"),
                      dict(dependency_header="sdk/*.h"), dict(dependency_header="/api.h"),
                      dict(dependency_header="../api.h"), dict(dependency_header="sdk//api.h"),
                      dict(dependency_header="api.h", profiles=["module"]),
                      dict(dependency_header="api.h", id="missingIncludeSystem")):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.change("cppcheck", advisories=[item | extra])
                policies.resolve("cppcheck", self.root)
        self.change("cppcheck", advisories=[dict(item, dependency_header="sdk/api.h")])
        policies.resolve("cppcheck", self.root)

    def test_modeled_headers_reject_wildcards_and_unreviewed_roots(self):
        for headers, roots in ((["linux/*"], ["src"]), (["../types.h"], ["src"]),
                               (["stdio.h"], ["other"]), ([], ["src"])):
            with self.subTest(headers=headers, roots=roots):
                self.change("cppcheck", omitted_system_headers=[{
                    "profiles": ["module"], "headers": headers, "source_roots": roots,
                    "dependency_headers": [], "reason": "Fixture."}])
                with self.assertRaises(ValueError):
                    policies.resolve("cppcheck", self.root)

    def test_dependency_header_policy_rejects_broad_names_and_non_cli_roots(self):
        for headers, roots in ((["netlink/*.h"], ["userspace/reader"]),
                               (["../netlink.h"], ["userspace/reader"]),
                               (["netlink/netlink.h"], ["src"]),
                               (["netlink.h", "netlink.h"], ["userspace/reader"])):
            with self.subTest(headers=headers, roots=roots):
                self.change("cppcheck", omitted_system_headers=[{
                    "profiles": ["reader"], "source_roots": roots, "dependency_headers": headers,
                    "headers": ["stdio.h"], "reason": "Fixture."}])
                with self.assertRaises(ValueError):
                    policies.resolve("cppcheck", self.root)

    def test_coverage_maps_must_be_declared_together_even_when_empty(self):
        manifest = self.policies / "project.json"
        project = json.loads(manifest.read_bytes())
        schema = Draft202012Validator(json.loads((KIT / "schemas/project.schema.json").read_bytes()))
        self.assertTrue(schema.is_valid(project))
        for key in ("source_groups", "coverage_sets"):
            data = {**project, key: {}}
            manifest.write_text(json.dumps(data))
            with self.subTest(key=key):
                self.assertFalse(schema.is_valid(data))
                with self.assertRaisesRegex(ValueError, "source_groups and coverage_sets together"):
                    discover(self.root)

    def test_coverage_groups_expand_only_for_consumers_that_request_them(self):
        manifest = self.policies / "project.json"
        project = json.loads(manifest.read_bytes())
        for groups in (None, [], {"BAD": ["src/*.c"]}, {"ok": []}, {"ok": ["../x.c"]},
                       {"ok": ["x.c", "x.c"]}, {"ok": ["."]}):
            members = list(groups) if groups else ["ok"]
            manifest.write_text(json.dumps(dict(project, source_groups=groups, coverage_sets={"module": members})))
            with self.subTest(groups=groups), self.assertRaisesRegex(
                    ValueError, "^(Expected .*coverage group|source_groups:)"):
                discover(self.root)
        groups = {"core": ["src/*.c"], "test": ["tests/**/*.c"]}
        project["source_groups"] = groups
        for sets in (None, {}, {"bad": []}, {"upperCase": ["core"]}, {"bad": ["typo"]},
                     {"bad": ["core", "core"]}, {"bad": [1]}):
            manifest.write_text(json.dumps(dict(project, coverage_sets=sets)))
            with self.subTest(sets=sets), self.assertRaises(ValueError):
                discover(self.root)
        manifest.write_text(json.dumps(dict(project, coverage_sets={"module": ["core"]})))
        for selector in ("typo", ["module"], None):
            self.change("sparse", coverage_set=selector)
            with self.subTest(selector=selector), self.assertRaises(ValueError):
                policies.resolve("sparse", self.root)
        self.change("sparse", coverage_set="module")
        rules = policies.resolve("sparse", self.root).rules
        self.assertEqual(rules["required_coverage"], {"core": groups["core"]})
        self.assertNotIn("source_groups", rules)
        self.assertNotIn("coverage_sets", rules)
        with self.assertRaisesRegex(ValueError, "coverage_set"):
            policies.resolve("smatch", self.root)
        self.change("smatch", coverage_set="module", required_coverage=["core"])
        with self.assertRaisesRegex(ValueError, "required_coverage"):
            policies.resolve("smatch", self.root)

    def test_analyzer_scopes_are_independent_and_drive_selection(self):
        source = self.root / "src/core/sample.c"
        self.assertTrue(Scope(self.root, policies.resolve("coccicheck", self.root).rules).includes(source))
        self.assertTrue(Scope(self.root, policies.resolve("checkpatch", self.root).rules).includes(source))
        self.change("coccicheck", scope="module")
        cli = self.root / "userspace/reader/main.c"
        self.assertFalse(Scope(self.root, policies.resolve("coccicheck", self.root).rules).includes(cli))
        self.assertTrue(Scope(self.root, policies.resolve("checkpatch", self.root).rules).includes(cli))

    def test_configured_roots_are_literal_in_full_and_git_selections(self):
        path = self.policies / "project.json"
        project = json.loads(path.read_text())
        project["scopes"]["sources"] = ["src/[owned]"]
        path.write_text(json.dumps(project))
        subprocess.run(["git", "-C", str(self.root), "init", "-q", "--template="], check=True)
        names = ["src/[owned]/source.c", "src/o/source.c"]
        for name in names:
            path = self.root / name
            path.parent.mkdir(parents=True)
            path.touch()
        subprocess.run(["git", "-C", str(self.root), "add", "src"], check=True)
        self.assertEqual(Scope(self.root, policies.resolve("checkpatch", self.root).rules).tracked(), [self.root / names[0]])
        selected = subprocess.check_output([
            "git", "-C", str(self.root), "ls-files", "-z", "--", *Scope(self.root, policies.resolve("checkpatch", self.root).rules).pathspecs()])
        self.assertEqual(selected, (names[0] + "\0").encode())

    def test_native_diagnostic_exclusion_tracks_the_opt_in(self):
        from tests.fixtures.project import project
        for analyzer in ("sparse", "smatch", "coccicheck"):
            ctx = project(self.root, analyzer)
            path = self.root / "src/vendor/file.c"
            self.assertTrue(ctx.scope.exclusion(path))
            with patch.dict(os.environ, INCLUDE_VENDOR="1"):
                self.assertTrue(ctx.scope.exclusion(path))
                self.assertFalse(project(self.root, analyzer).scope.exclusion(path))
            self.assertFalse(ctx.scope.exclusion(self.root / "src/vendor-other/file.c"))

    def test_malformed_or_missing_policy_cannot_select_an_empty_success(self):
        path = self.policies / "project.json"
        original = path.read_text()
        for contents in ("{", original.replace('"version": 1', '"version": 99'),
                         original.replace('"scopes":', '"scope":'),
                         original.replace('"version": 1', '"version": 1, "version": 1')):
            with self.subTest(contents=contents[:30]):
                path.write_text(contents)
                with self.assertRaises(ValueError):
                    Scope(self.root, policies.resolve("sparse", self.root).rules).includes(self.root / "src/file.c")
        path.unlink()
        with self.assertRaisesRegex(ValueError, "Missing project manifest"):
            Scope(self.root, policies.resolve("sparse", self.root).rules).includes(self.root / "src/file.c")

    def test_one_tool_never_reads_another_tools_settings(self):
        (self.policies / "cppcheck/config.json").write_text("{")
        ctx = AnalysisContext.create(discover(self.root), "checkpatch")
        self.assertTrue(ctx.rules["source_roots"])
        with self.assertRaises(ValueError):
            policies.resolve("cppcheck", self.root)
        (self.policies / "sparse/config.json").unlink()
        with self.assertRaisesRegex(ValueError, "missing analyzer configs"):
            policies.resolve("sparse", self.root)

    def test_module_profile_does_not_infer_a_compilation_target(self):
        profiles = json.loads((self.policies / "cppcheck/config.json").read_text())["profiles"]
        for row in profiles:
            del row["build"]["target"]
        self.change("cppcheck", profiles=profiles)
        with self.assertRaisesRegex(ValueError, "missing build.target.*module"):
            policies.resolve("cppcheck", self.root)

    def test_profiles_cannot_select_inputs_outside_source_scope(self):
        path = self.policies / "cppcheck/config.json"
        doc = json.loads(path.read_text())
        module = next(row for row in doc["profiles"] if row["name"] == "module")
        for root, message in (("elsewhere", "outside source scope"),
                              ("userspace/reader", "overlapping profiles")):
            module["roots"] = [root]
            module["build"]["target"] = "programs"
            path.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, message):
                policies.resolve("cppcheck", self.root)

    def test_missing_build_inputs_and_invalid_api_options_fail_validation(self):
        path = self.policies / "cppcheck/config.json"
        config = json.loads(path.read_text())
        del config["profiles"][0]["build"]["libraries"]
        path.write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, "build fields"):
            policies.resolve("cppcheck", self.root)
        self.change("clang-tidy", api_options={"check": 42})
        with self.assertRaisesRegex(ValueError, "api_options"):
            policies.resolve("clang-tidy", self.root)

    def test_project_must_choose_analyzer_settings(self):
        required = {
            "clang-tidy": ["checks"],
            "csa": ["checkers"],
            "cppcheck": ["enabled", "check_level", "inconclusive"],
            "checkpatch": ["strict", "max_line_length"],
            "coccicheck": ["skip_non_report_rules"],
        }
        for tool, keys in required.items():
            path = self.policies / tool / "config.json"
            original = json.loads(path.read_bytes())
            schema = Draft202012Validator(json.loads((KIT / "schemas" / f"{tool}.schema.json").read_bytes()))
            schema.validate(original)
            for key in keys:
                with self.subTest(tool=tool, key=key):
                    policy = original.copy()
                    del policy[key]
                    self.assertFalse(schema.is_valid(policy))
                    path.write_text(json.dumps(policy))
                    with self.assertRaisesRegex(ValueError, key):
                        policies.resolve(tool, self.root)
            path.write_text(json.dumps(original))

    def test_omitting_version_comparisons_grants_no_exception(self):
        path = self.policies / "checkpatch/config.json"
        config = json.loads(path.read_bytes())
        self.assertNotIn("version_comparisons", config)
        implicit = policies.resolve("checkpatch", self.root).rules
        self.assertEqual(implicit["version_comparisons"], [])
        self.change("checkpatch", version_comparisons=[])
        self.assertEqual(policies.resolve("checkpatch", self.root).rules, implicit)
        self.change("checkpatch", version_comparisons=None)
        with self.assertRaisesRegex(ValueError, "version_comparisons"):
            policies.resolve("checkpatch", self.root)

    def test_macro_exceptions_require_definition_origin_and_caller_for_other_checks(self):
        path = self.policies / "clang-tidy/config.json"
        schema = Draft202012Validator(json.loads((KIT / "schemas/clang-tidy.schema.json").read_bytes()))
        rule = dict(id="bugprone-sizeof-expression", macro="READ", message="pointer sizeof",
                    file="src/read.h", reason="Native type check", source_pattern="READ")
        for invalid in (rule, dict(rule, origin="any"), dict(rule, origin="project", file="../read.h"),
                        {k: v for k, v in dict(rule, origin="kernel").items() if k != "source_pattern"}):
            with self.subTest(invalid=invalid):
                self.change("clang-tidy", macro_exceptions=[invalid])
                self.assertFalse(schema.is_valid(json.loads(path.read_bytes())))
                with self.assertRaisesRegex(ValueError, "macro_exceptions"):
                    policies.resolve("clang-tidy", self.root)

    def test_clang_checks_are_exact_project_lists(self):
        for tool, key, names in (("clang-tidy", "checks", ["linuxkernel-must-check-errs", "bugprone-branch-clone"]),
                                 ("csa", "checkers", ["nullability", "deadcode"])):
            self.change(tool, **{key: names})
            self.assertEqual(policies.resolve(tool, self.root).rules[key], names)
            for invalid in ([], names * 2, ["*"]):
                with self.subTest(tool=tool, invalid=invalid):
                    self.change(tool, **{key: invalid})
                    with self.assertRaisesRegex(ValueError, key):
                        policies.resolve(tool, self.root)

    def test_clang_policy_rejects_relative_check_lists(self):
        for tool, key in (("clang-tidy", "extra_checks"), ("clang-tidy", "disabled_checks"),
                          ("csa", "extra_checkers")):
            path = self.policies / tool / "config.json"
            original = path.read_bytes()
            self.change(tool, **{key: []})
            with self.subTest(tool=tool, key=key), self.assertRaisesRegex(ValueError, key):
                policies.resolve(tool, self.root)
            path.write_bytes(original)

    def test_api_extensions_require_the_corresponding_check(self):
        for key in ("string_compare_functions", "checked_functions"):
            self.change("clang-tidy", **{key: ["cmp"]})
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                policies.resolve("clang-tidy", self.root)
            self.change("clang-tidy", **{key: []})

    def test_typed_api_lists_are_checked_before_native_execution(self):
        key = "bugprone-suspicious-string-compare.StringCompareLikeFunctions"
        self.change("clang-tidy", checks=["bugprone-suspicious-string-compare", "bugprone-unused-return-value"])
        for changes in (dict(string_compare_functions=["first,second"]),
                        dict(string_compare_functions=["first", "first"]),
                        dict(string_compare_functions="first"), dict(checked_functions=["foo;bar"]),
                        dict(check_options=[dict(name=key, value="first", reason="Replace native list.")])):
            self.change("clang-tidy", string_compare_functions=[], checked_functions=[], check_options=[])
            self.change("clang-tidy", **changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                policies.resolve("clang-tidy", self.root)

    def test_manifest_declares_every_analyzer_and_only_its_configs(self):
        path = self.policies / "project.json"
        original = json.loads(path.read_text())
        for inventory in (None, [], ["sparse"], [*original["analyzers"], "unknown"]):
            with self.subTest(inventory=inventory), self.assertRaisesRegex(ValueError, "analyzer|undeclared"):
                data = original.copy()
                del data["analyzers"]
                if inventory is not None:
                    data["analyzers"] = inventory
                path.write_text(json.dumps(data))
                discover(self.root)

    def test_cppcheck_requires_a_literal_checkout_prefix(self):
        for name in ("checkout*", "checkout?"):
            with self.subTest(name=name):
                root = self.root / name
                copy_config(root)
                policies.resolve("checkpatch", root)
                with self.assertRaisesRegex(ValueError, "Cppcheck cannot use"):
                    policies.resolve("cppcheck", root)

    def test_only_active_roots_of_selected_analyzers_are_required(self):
        path = self.policies / "project.json"
        data = json.loads(path.read_text())
        data["scopes"]["sources"].append("src/vendor/headers")
        path.write_text(json.dumps(data))
        policies.resolve("checkpatch", self.root)
        with patch.dict(os.environ, INCLUDE_VENDOR="1"):
            policies.resolve("sparse", self.root)
            with self.assertRaisesRegex(ValueError, "src/vendor/headers"):
                policies.resolve("checkpatch", self.root)

    def test_optional_fields_expand_without_accepting_null_or_misspellings(self):
        path = self.policies / "project.json"
        data = json.loads(path.read_text())
        del data["source_suffixes"], data["exclude_files"], data["extra_exclusions_env"]
        data["exclude_directories"] = [{"path": "vendor", "reason": "Imported"}]
        path.write_text(json.dumps(data))
        config = self.policies / "clang-tidy/config.json"
        values = json.loads(config.read_text())
        keep = {key: values[key] for key in ("scope", "coverage", "checks")}
        config.write_text(json.dumps(keep))
        resolved = policies.resolve("clang-tidy", self.root)
        rules = resolved.rules
        self.assertEqual(resolved.settings["extensions"], {})
        self.assertEqual(rules["source_suffixes"], [".c", ".h"])
        self.assertEqual(rules["exclude_files"], [])
        self.assertEqual(rules["exclude_directories"], [dict(path="vendor", reason="Imported",
                                                           unless_env="", submodule=False)])
        for key in values.keys() - keep.keys():
            self.assertEqual(rules[key], values[key])
        for bad in ({"check_options": None}, {"check_option": []}):
            config.write_text(json.dumps(keep | bad))
            with self.assertRaisesRegex(ValueError, "check_option"):
                policies.resolve("clang-tidy", self.root)

    def test_directory_selectors_are_unambiguous(self):
        path = self.policies / "project.json"
        data = json.loads(path.read_text())
        for bad in ({}, {"path": "."}, {"path": "../bad"}, {"path": "src", "glob": "**/src"},
                    {"path": "src", "unless_env": "BAD NAME=1"},
                    {"glob": "src"}, {"glob": "**/../src"}, {"glob": "**/src/**"},
                    {"glob": "**/src", "submodule": True}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                data["exclude_directories"] = [dict(bad, reason="Imported")]
                path.write_text(json.dumps(data))
                discover(self.root)

    def test_scope_and_common_fields_are_required(self):
        self.change("sparse", scope="typo")
        with self.assertRaisesRegex(ValueError, "scope"):
            policies.resolve("sparse", self.root)
        self.change("sparse", scope="module", exclude_directories=[])
        with self.assertRaisesRegex(ValueError, "shared"):
            policies.resolve("sparse", self.root)

    def test_policy_rejects_unexplained_suppressions(self):
        self.change("checkpatch", disabled_checks=[{"id": "FIXTURE", "reason": ""}])
        with self.assertRaisesRegex(ValueError, "reason"):
            policies.resolve("checkpatch", self.root)

    def test_submodule_keeps_command_config_without_parent_bindings(self):
        with patch.dict(os.environ, GIT_DIR=str(self.root / ".git"), GIT_WORK_TREE=str(self.root),
                        GIT_INDEX_FILE=str(self.root / "index"), GIT_CONFIG_COUNT="1",
                        GIT_CONFIG_KEY_0="fixture.first", GIT_CONFIG_VALUE_0="one",
                        GIT_CONFIG_PARAMETERS="'fixture.second'='two'"):
            env = submodule_environment(self.root)
        self.assertFalse({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"} & env.keys())
        settings = subprocess.check_output(
            ["git", "config", "--get-regexp", r"^fixture\."], cwd=self.root, env=env, text=True)
        self.assertCountEqual(settings.splitlines(), ["fixture.first one", "fixture.second two"])

    def test_cppcheck_inventory_uses_git_with_external_metadata(self):
        metadata = self.root / "metadata"
        (self.root / ".git").rename(metadata)
        (self.root / ".gitignore").write_text("src/generated.h\n")
        for name in ("api.h", "generated.h"):
            (self.root / "src" / name).write_text(
                "/* cppcheck-suppress variableScope ; The API fixes the declaration site. */\nint cursor;\n")
        with patch.dict(os.environ, GIT_DIR=str(metadata), GIT_WORK_TREE=str(self.root)):
            entries = policies.describe("cppcheck", self.root)["inline_exceptions"]
        self.assertEqual([entry["file"] for entry in entries], ["src/api.h"])

    def test_cppcheck_inventory_includes_new_and_excluded_sources(self):
        source = self.root / "src/core/sample.c"
        source.parent.mkdir(parents=True)
        source.write_text("\n"
                          "/* cppcheck-suppress variableScope symbolName=cursor ; An iterator owns this cursor. */\n"
                          "int cursor;\n")
        with patch.dict(os.environ, SAMPLE_EXCLUDE_DIRS="src/core"):
            entries = policies.describe("cppcheck", self.root)["inline_exceptions"]
        entry, = entries
        self.assertEqual((entry["rule"], entry["symbol"], entry["line"]),
                         ("variableScope", "cursor", 3))
        self.assertFalse(entry["selected_by_policy"])
        self.assertIn("symbolName=cursor", "\n".join(policy_report.exception_lines(entries)))
        source.write_text(source.read_text().replace("variableScope", "syntaxError"))
        with self.assertRaisesRegex(ValueError, "analysis integrity"):
            policies.describe("cppcheck", self.root)

    def test_native_config_rejects_duplicate_or_injected_rule_names(self):
        for ids in (("SPACING", "SPACING"), ("SPACING\n--fix-inplace",), ("*",)):
            self.change("checkpatch", disabled_checks=[
                {"id": name, "reason": "Fixture."} for name in ids])
            with self.assertRaisesRegex(ValueError, "diagnostic IDs"):
                policies.resolve("checkpatch", self.root)

    def test_compiler_warning_requires_a_normalized_primary_path_when_scoped(self):
        rule = dict(id="clang-diagnostic-example", requires_flag="-Wexample", reason="Fixture.")
        for fields in [dict(file=f) for f in ("", ".", "./a.c", "/a.c", "src/../a.c", "a//b.c", None)] + [
                {"files": ["a.c"]}, {"id": "clang-diagnostic-error"}]:
            self.change("clang-tidy", compiler_warnings=[dict(rule, **fields)])
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                policies.resolve("clang-tidy", self.root)
        self.change("clang-tidy", compiler_warnings=[rule, dict(rule, file="include/api.h")])
        policies.resolve("clang-tidy", self.root)

    def test_policy_cannot_override_required_tool_setup(self):
        for name, field, value in (("smatch", "options", []),
                                   ("cppcheck", "replace_kernel_header_bodies", False)):
            self.change(name, **{field: value})
            with self.assertRaises(ValueError):
                policies.resolve(name, self.root)

    def test_only_active_directories_require_a_checker_header(self):
        manifest = self.policies / "project.json"
        data = json.loads(manifest.read_text())
        header = {"path": "src/vendor/model.h", "reason": "Optional library.",
                  "source_dirs": ["src/vendor/lib", "src/core"]}
        manifest.write_text(json.dumps(dict(data, checker_includes=[header])))
        with self.assertRaisesRegex(ValueError, "model.h"):
            policies.validate_references("sparse", self.root)

        os.environ["SAMPLE_EXCLUDE_DIRS"] = str(self.root / "src/core")
        disabled = policies.describe("sparse", self.root)
        self.assertEqual(disabled["tool_setup"]["checker_includes"],
                         [dict(header, active_source_dirs=[])])
        self.assertEqual(disabled["native_files_sha256"], {})
        os.environ["INCLUDE_VENDOR"] = "1"
        with self.assertRaisesRegex(ValueError, "model.h"):
            policies.validate_references("sparse", self.root)

        model = self.root / header["path"]
        model.parent.mkdir()
        model.write_text("model")
        enabled = policies.describe("sparse", self.root)
        self.assertEqual(enabled["tool_setup"]["checker_includes"],
                         [dict(header, active_source_dirs=["src/vendor/lib"])])
        self.assertIn(header["path"], enabled["native_files_sha256"])
        del os.environ["SAMPLE_EXCLUDE_DIRS"]
        both = policies.describe("sparse", self.root)
        self.assertNotEqual(both["configuration_sha256"], enabled["configuration_sha256"])

    def test_checker_header_directories_use_normalized_project_paths(self):
        manifest = self.policies / "project.json"
        data = json.loads(manifest.read_text())
        for invalid in (None, "src", [], [False], [""], ["/src"], ["src/../other"],
                        ["src/"], ["src//core"], ["src", "src"]):
            entry = {"path": "model.h", "reason": "Fixture.", "source_dirs": invalid}
            manifest.write_text(json.dumps(dict(data, checker_includes=[entry])))
            with self.subTest(dirs=invalid), self.assertRaisesRegex(ValueError, "source_dirs"):
                discover(self.root)

    def test_clang_header_targets_share_exclusions_and_model_validation(self):
        manifest = self.policies / "project.json"
        data = json.loads(manifest.read_bytes())
        header = dict(path="model.h", targets=["driver"], source_dirs=["src/vendor"], reason="Fixture.")
        for invalid in [dict(targets=names) for names in ([], ["all"], ["foreign"], ["driver", "driver"])] + [
                dict(builtin_headers=1), dict(extra=True), dict(source_dirs=["../outside"])]:
            manifest.write_text(json.dumps(dict(data, clang_includes=[dict(header, **invalid)])))
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "clang_includes"):
                policies.resolve("csa", self.root)
        manifest.write_text(json.dumps(dict(data, checker_includes=[header])))
        with self.assertRaisesRegex(ValueError, "unknown fields"):
            policies.resolve("sparse", self.root)
        manifest.write_text(json.dumps(dict(data, clang_includes=[header])))
        self.assertEqual(policies.describe("clang-tidy", self.root)["native_files_sha256"], {})
        os.environ["INCLUDE_VENDOR"] = "1"
        for tool in ("sparse", "smatch", "cppcheck"):
            self.assertNotIn("clang_includes", policies.describe(tool, self.root)["tool_setup"])
        for tool in ("csa", "clang-tidy"):
            with self.assertRaisesRegex(ValueError, "model.h"):
                policies.validate_references(tool, self.root)
            self.assertEqual(policies.resolve(tool, self.root, target="programs").model_hashes(), {})
        (self.root / "model.h").symlink_to(self.policies / "project.json")
        policy = policies.resolve("clang-tidy", self.root)
        self.assertEqual(list(policy.headers(self.root / "src/vendor/sub/a.c", "driver"))[0]["path"], "model.h")
        self.assertEqual(list(policy.headers(self.root / "src/vendor2/a.c", "driver")), [])
        self.assertEqual(list(policy.headers(self.root / "src/vendor/a.c", "programs")), [])
        (self.root / "model.h").unlink()
        (self.root / "model.h").symlink_to(Path(__file__).resolve())
        with self.assertRaisesRegex(ValueError, "model.h"):
            policy.model_hashes()

    def test_checker_headers_are_project_relative_and_specific_to_kbuild(self):
        path = self.policies / "project.json"
        data = json.loads(path.read_text())
        model = self.root / "model.h"
        model.write_text("before")
        checker = {"path": "model.h", "reason": "Fixture."}
        path.write_text(json.dumps(dict(data, checker_includes=[checker])))
        before = {name: policies.describe(name, self.root)["configuration_sha256"]
                  for name in ("sparse", "smatch", "checkpatch")}
        model.write_text("after")
        for name, digest in before.items():
            current = policies.describe(name, self.root)
            self.assertEqual(digest == current["configuration_sha256"], name == "checkpatch")
            self.assertEqual("checker_includes" in current["tool_setup"], name != "checkpatch")

        (self.root / "outside.h").symlink_to(Path(__file__).resolve())
        for entries in ([checker, checker], [dict(checker, reason=" ")],
                        [dict(checker, when={})], [dict(checker, path="src")],
                        [dict(checker, path="outside.h")], [dict(checker, path="../escape.h")],
                        [dict(checker, path=str(model))], [dict(checker, path="absent.h")]):
            path.write_text(json.dumps(dict(data, checker_includes=entries)))
            with self.subTest(entries=entries), self.assertRaisesRegex(ValueError, "checker_includes"):
                policies.validate_references("sparse", self.root)


if __name__ == "__main__":
    unittest.main()
