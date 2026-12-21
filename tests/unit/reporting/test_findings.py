"""Verify the relationship between native diagnostics, policy decisions and public counts."""

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from jsonschema import Draft202012Validator

from osa_k.analyzers.clang_tidy.driver import finish as finish_tidy
from tests.fixtures.cppcheck import classify as diagnostics
from osa_k.analyzers.csa.driver import finish as finish_csa
from osa_k.analyzers.sparse_smatch.diagnostics import select_findings
from osa_k.reporting.audit import audit, native_declarations
from osa_k.reporting.diagnostics import diagnostic_summary, group_cppcheck, render
from osa_k.reporting.result import AnalysisResult
from osa_k.reporting.snapshot import check_findings
from tests.fixtures.project import KIT, load, project


class FindingsTest(unittest.TestCase):
    root = Path("/project")

    def evidence(self, ctx, active):
        tool = ctx.policy.name
        result = AnalysisResult.assessed(tool, int(bool(active)), findings=active)
        data = ctx.findings.record(result)
        check_findings(result.record(), data)
        Draft202012Validator(json.loads((KIT / "schemas/findings.schema.json").read_bytes())).validate(data)
        return data

    def test_clang_header_exclusion_is_explicit_and_local_to_the_primary_position(self):
        for tool, finish in (("clang-tidy", finish_tidy), ("csa", finish_csa)):
            for enabled, include in ((False, "0"), (True, "0"), (True, "1")):
                with self.subTest(tool=tool, enabled=enabled, include=include), patch.dict(
                        "os.environ", INCLUDE_VENDOR=include, SAMPLE_EXCLUDE_DIRS="src/temp"):
                    rules = load(tool)
                    if enabled:
                        rules["external_diagnostics"].insert(0, dict(origin="excluded_headers", reason="Imported"))
                    ctx = project(self.root, tool, rules)
                    checker = "core.NullDereference" if tool == "csa" else "bugprone-sizeof-expression"
                    primary = "/project/src/vendor/lib.h"
                    note = dict(file=primary, line=4, column=1, message="expansion")
                    rows = [dict(file=path, line=1, column=1, offset=0, checker=checker, message="test",
                                 notes=[note], calls=[note]) for path in
                            (primary, "/project/src/unit.c", "/project/src/vendor/lib.c", "/other/src/vendor/lib.h",
                             "/project/src/temp/x.h", "/project/src/vendor-other/lib.h")]
                    rows.append(dict(rows[0], checker="clang-diagnostic-conversion"))
                    records = [dict(file=rows[1]["file"], kernel_roots=[], original=[], command_index=1,
                                    target="driver", kind="kernel", findings=rows)]
                    suppressed = enabled and include == "0"
                    count = len(rows) - int(suppressed)
                    self.assertEqual(finish(ctx, {"source_exceptions": []}, records), count)
                    data = self.evidence(ctx, count)
                    self.assertEqual([r["suppressed"] for r in data["findings"]], [suppressed] + [False] * 6)
                    if suppressed:
                        self.assertEqual(data["findings"][0]["reason"], "External sources.")
                        declaration, = data["declarations"].values()
                        self.assertEqual(declaration["policy_reason"], "Imported")

    def test_tidy_group_keeps_both_targets_and_mixed_dispositions(self):
        checker = "clang-diagnostic-example"
        item = dict(id=checker, requires_flag="-Wexample", reason="Compiler compatibility")
        ctx = project(self.root, "clang-tidy", dict(load("clang-tidy"), compiler_warnings=[item]))
        row = dict(file="/project/src/shared.h", line=2, offset=4, column=1, checker=checker, message="test",
                   notes=[dict(file="/outside/kernel.h", line=4, column=8, message="expanded here")])
        records = [dict(file="/project/src/a.c", original=flags, kernel_roots=[], findings=[row.copy()],
                        command_index=i, target=target, kind=kind)
                   for i, (target, kind, flags) in enumerate([("driver", "kernel", ["-Wexample"]),
                                                             ("programs", "userspace", [])])]
        self.assertEqual(finish_tidy(ctx, {}, records), 1)
        data = self.evidence(ctx, 1)
        group, = data["findings"]
        self.assertEqual(group["file"], "src/shared.h")
        self.assertFalse(group["suppressed"])
        self.assertEqual((data["counts"]["total"], data["native_counts"]["total"]), (1, 2))
        summary = diagnostic_summary(data, 1)
        self.assertEqual(summary["occurrences"], dict(total=2, active=1, suppressed=1))
        self.assertEqual(summary["examples"][0]["active_occurrences"], 1)
        kernel, user = group["occurrences"]
        self.assertEqual(kernel["reason"], "Compiler compatibility")
        self.assertIsNone(user["reason"])
        self.assertIsNone(kernel["notes"][0]["file"])
        self.assertEqual(kernel["notes"][0]["external_file"], "/outside/kernel.h")
        self.assertNotEqual(kernel["fingerprint"], user["fingerprint"])
        user["action"]["target"] = "driver"
        with self.assertRaisesRegex(ValueError, "identity"):
            check_findings(dict(analyzer="clang-tidy", findings=1), data)

    def test_warning_scope_uses_primary_location_and_audits_verified_actions(self):
        checker = "clang-diagnostic-example"
        rule = dict(id=checker, requires_flag="-Wexample", reason="Local ABI")
        rules = [dict(rule, file=name) for name in ("src/local.h", "src/a.c", "src/unseen.h", "src/b.c")]
        policy = dict(load("clang-tidy"), compiler_warnings=rules)
        ctx = project(self.root, "clang-tidy", policy)
        note = dict(file="/project/src/a.c", line=3, column=1, message="expanded from macro 'CALL'")
        rows = [dict(file=name, offset=0, line=1, column=1, checker=checker, message="test", notes=[note])
                for name in ("/project/src/local.h", "/project/src/other.h", "/external/src/local.h")]
        record = dict(file=note["file"], kernel_roots=[], original=["-Wexample"], state="complete",
                      command_index=0, target="driver", kind="kernel", findings=rows)
        second = dict(record, file="/project/src/b.c", command_index=1, original=["-D", "-Wexample"], findings=[])
        self.assertEqual(finish_tidy(ctx, {}, [record, second]), 2)
        data = self.evidence(ctx, 2)
        self.assertEqual([row["suppressed"] for row in data["findings"]], [True, False, False])
        run = dict(analyzer="clang-tidy", project="sample", outcome="findings",
                   commit={"output": "revision"}, osa_k={"output": "kit"}, project_info={}, tool={}, coverage=None)
        for selection, state in (({}, "unused_candidate"), ({"scope": "driver"}, "partial")):
            run["selection"] = dict(mode="full", **selection)
            with patch("osa_k.reporting.audit.saved_report",
                       return_value=(run, {}, data, dict(configured_policy=policy, inline_exceptions=[]))):
                result = audit("clang-tidy", self.root)
            self.assertEqual([r["state"] for r in result["declarations"]], ["applied", state, "partial", "partial"])
        data["declarations"]["compiler_warnings/0"]["file"] = "src/other.h"
        with self.assertRaisesRegex(ValueError, "suppression reference"):
            check_findings(dict(analyzer="clang-tidy", findings=2), data)

    def test_warning_exception_uses_the_last_explicit_control(self):
        flag = "-Wno-sign-compare"
        rule = dict(id="clang-diagnostic-sign-compare", requires_flag=flag, reason="ABI", file="src/a.c")
        policy = dict(load("clang-tidy"), compiler_warnings=[rule])
        for flags, applies in (([flag, "-Wextra"], True), ([flag, "-Wsign-compare"], False),
                               (["-Wsign-compare", flag], True), ([flag, "-Werror=sign-compare"], False),
                               ([flag, "-Wno-error=sign-compare"], True),
                               ([flag, "-Xassembler", "-Wsign-compare"], True)):
            with self.subTest(flags=flags):
                ctx = project(self.root, "clang-tidy", policy)
                row = dict(file="/project/src/a.c", line=1, column=1, offset=0, checker=rule["id"], message="test")
                record = dict(file=row["file"], kernel_roots=[], original=["clang", *flags],
                              command_index=0, target="driver", kind="kernel", state="complete", findings=[row])
                status = int(not applies)
                self.assertEqual(finish_tidy(ctx, {}, [record]), status)
                data = self.evidence(ctx, status)
                self.assertEqual(data["declarations"]["compiler_warnings/0"]["eligible_actions"], int(applies))
                self.assertEqual(data["findings"][0]["suppressed"], applies)

    def test_forwarded_options_neither_suppress_warnings_nor_establish_eligibility(self):
        rule = dict(id="clang-diagnostic-sign-compare", requires_flag="-W", reason="Local ABI")
        policy = dict(load("clang-tidy"), compiler_warnings=[rule, dict(rule, file="src/a.c")])
        row = dict(file="/project/src/a.c", line=1, column=1, offset=0, checker=rule["id"], message="test")
        for option in ("-Xassembler", "-Xlinker", "-Xpreprocessor"):
            for warning in (True, False):
                with self.subTest(option=option, warning=warning):
                    ctx = project(self.root, "clang-tidy", policy)
                    record = dict(file=row["file"], kernel_roots=[],
                                  original=["clang", option, "-W", "-Wsign-compare"],
                                  command_index=0, target="driver", kind="kernel", state="complete",
                                  findings=[row.copy()] if warning else [])
                    self.assertEqual(finish_tidy(ctx, {}, [record]), int(warning))
                    data = self.evidence(ctx, int(warning))
                    self.assertEqual(data["declarations"]["compiler_warnings/1"]["eligible_actions"], 0)
                    if warning:
                        self.assertFalse(data["findings"][0]["suppressed"])

    def test_tidy_reports_every_matching_policy_in_precedence_order(self):
        warning = dict(id="clang-diagnostic-unused-parameter", requires_flag="-Wextra", reason="First")
        macro = dict(id="bugprone-sizeof-expression", message="test", file="include/test.h",
                     origin="kernel", macro="READ_ONCE", source_pattern="READ_", reason="First")
        policy = dict(load("clang-tidy"),
                      compiler_warnings=[warning, dict(warning, requires_flag="-Wunused-parameter", reason="Second")],
                      macro_exceptions=[macro, dict(macro, source_pattern="READ_ONCE", reason="Second")])
        ctx = project(self.root, "clang-tidy", policy)
        row = dict(file="/project/src/a.c", line=1, column=1, offset=0, message="test",
                   notes=[dict(file="/kernel/include/test.h", line=3, column=1,
                               message="expanded from macro 'READ_ONCE'")])
        record = dict(file=row["file"], kernel_roots=["/kernel"], original=["-Wextra", "-Wunused-parameter"],
                      command_index=0, target="driver", kind="kernel",
                      findings=[dict(row, checker=item["id"]) for item in (warning, macro)])
        with patch("osa_k.analyzers.clang_tidy.diagnostics.source_bytes", return_value=b"READ_ONCE(x)"):
            self.assertEqual(finish_tidy(ctx, {}, [record]), 0)
        data = self.evidence(ctx, 0)
        for finding, group in zip(data["findings"], ("compiler_warnings", "macro_exceptions"), strict=True):
            self.assertEqual(finding["matches"], [f"{group}/0", f"{group}/1"])
            self.assertEqual(finding["reason"], "First")
        run = dict(analyzer="clang-tidy", project="sample", selection={"mode": "full"}, outcome="clean",
                   commit={"output": "revision"}, osa_k={"output": "kit"}, project_info={}, tool={}, coverage=None)
        with patch("osa_k.reporting.audit.saved_report",
                   return_value=(run, {}, data, dict(configured_policy=policy, inline_exceptions=[]))):
            result = audit("clang-tidy", self.root)
        self.assertEqual(result["states"], {"applied": 2, "shadowed": 2})
        self.assertEqual([(d["matches"], d["applied"]) for d in result["declarations"]], [(1, 1), (1, 0)] * 2)
        self.assertEqual([pair["shared_hits"] for pair in result["overlaps"]], [1, 1])

    def test_csa_retains_caller_and_endpoint_without_double_counting_a_frame(self):
        ctx = project(self.root, "csa")
        entry = dict(file="src/unit.c", line=1, end_line=8, scope="file", rule="example",
                     comment_line=1, reason="File rule")
        local = dict(entry, scope="line", comment_line=5, line=6, end_line=6, reason="Caller rule")
        call = dict(file="/project/src/unit.c", line=6, column=2)
        row = dict(file=call["file"], line=3, column=4, checker="example", message="test", calls=[call, call])
        records = [dict(file=call["file"], kernel_roots=[], findings=[row], command_index=2,
                        target="driver", kind="kernel")]
        self.assertEqual(finish_csa(ctx, {"source_exceptions": [entry, local]}, records), 0)
        finding, = self.evidence(ctx, 0)["findings"]
        self.assertEqual(finding["calls"][0]["file"], entry["file"])
        self.assertEqual(finding["reason"], "File rule")
        self.assertEqual(len(finding["matches"]), 2)
        self.assertEqual(finding["action"]["command_index"], 2)

    def test_cppcheck_dependency_diagnostics_match_the_audit_schema(self):
        policy = dict(load("cppcheck"), diagnostic_dependencies=[dict(directory="vendor", reason="Imported.")])
        ctx = project(self.root, "cppcheck", policy)
        result = dict(advisory_rules=[], profile="driver", batch=1, build_target="kernel")
        diagnostics(ctx, "vendor/api.h:2:7: style: diagnostic [example]", result=result)
        data = self.evidence(ctx, 0)
        run = dict(analyzer="cppcheck", project="sample", selection={"mode": "files"}, outcome="clean",
                   commit={"output": "revision"}, osa_k={"output": "kit"}, project_info={}, tool={}, coverage=None)
        with patch("osa_k.reporting.audit.saved_report",
                   return_value=(run, {}, data, dict(configured_policy=policy, inline_exceptions=[]))):
            report = audit("cppcheck", self.root)
        self.assertEqual(report["declarations"][0]["scope"], "dependency")
        Draft202012Validator(json.loads((KIT / "schemas/audit.schema.json").read_bytes())).validate(report)

    def test_cppcheck_advice_does_not_claim_hidden_native_suppressions(self):
        rule = dict(id="example", file="src/*", profiles=["driver"], reason="First rule")
        rules = [rule, dict(rule, file="src/a.c", reason="Narrow rule")]
        ctx = project(self.root, "cppcheck", dict(load("cppcheck"), advisories=rules))
        result = dict(advisory_rules=rules, profile="driver", batch=2, build_target="kernel")
        diagnostics(ctx, "src/a.c:2:7: style: diagnostic [example]\n"
                    "/project/src/a.c:8: note: caller\n"
                    "src/a.c:3: error: another diagnostic [example]\n"
                    "nofile:0: information: Active checkers: 1/2 [checkersReport]\n", rules, result=result)
        advisory, error = self.evidence(ctx, 1)["findings"]
        self.assertEqual(advisory["column"], 7)
        self.assertEqual(advisory["context"], ["src/a.c:8: note: caller"])
        self.assertEqual(advisory["reason"], "First rule")
        self.assertEqual(len(advisory["matches"]), 2)
        self.assertFalse(error["suppressed"])
        self.assertEqual(error["action"]["batch"], 2)
        native, = native_declarations("cppcheck", dict(inline_exceptions=[rule]))
        self.assertEqual(native["state"], "unobservable")
        self.assertIsNone(native["matches"])

    def test_kbuild_records_keep_only_selected_diagnostics_and_their_notes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "checker.log"
            for tool, location, severity in (("sparse", "2:4:", "warning"), ("smatch", "2 f()", "warn")):
                reports = Mock()
                reports.log_path.return_value = root / "selected.log"
                ctx = replace(project(root, tool), reports=reports)
                log.write_text(f"a.c:{location} {severity}: test\nnote: see declaration\n"
                               "other.c:5:4: warning: outside selection\n")
                self.assertEqual(select_findings(ctx, [dict(file=str(root / "src/a.c"), directory=root / "src", log=log)],
                                                 ["src/a.c"], tool, explicit=True), 1)
                row, = self.evidence(ctx, 1)["findings"]
                self.assertEqual(row["file"], "src/a.c")
                self.assertEqual(row["context"], ["note: see declaration"])
                self.assertEqual(row["severity"], severity)
                self.assertEqual(row["function"], "f()" if tool == "smatch" else None)

    def test_reject_inconsistent_verdict(self):
        ctx = project(self.root, "cppcheck")
        with self.assertRaisesRegex(ValueError, "disagree"):
            ctx.findings.record(AnalysisResult.assessed("cppcheck", 1, findings=1))

    def test_group_cppcheck_occurrences_without_losing_context_or_decisions(self):
        ctx = project(self.root)
        key = ctx.findings.declare("advisories/0", dict(scope="policy", rule="example", reason="Reviewed."))
        base = dict(file="src/header.h", line=3, column=7, severity="style", rule="example", message="warning",
                    context=["src/input.c:2: note: caller"])
        for i, change in enumerate([{}, dict(matches=[key]), dict(line=4), dict(column=8),
                                    dict(context=[]), dict(message="other"), dict(severity="warning"),
                                    dict(file=None, line=0), dict(file=None, line=0)]):
            profile = "app" if i == 1 else "driver"
            ctx.findings.add(**(base | change), action=dict(profile=profile, target=profile, batch=i + 1))
        data = self.evidence(ctx, 8)
        original = json.dumps(data)
        result = group_cppcheck(data)
        self.assertEqual(json.dumps(data), original)
        self.assertEqual(len(result["groups"]), 8)
        self.assertEqual(result["group_counts"], dict(total=8, active=8, suppressed=0))
        summary = diagnostic_summary(data, 2)
        self.assertEqual(summary["occurrences"], dict(total=9, active=8, suppressed=1))
        self.assertEqual([x["active_occurrences"] for x in summary["examples"]], [1, 1])
        first = result["groups"][0]
        self.assertEqual((first["active"], first["suppressed"]), (1, 1))
        self.assertEqual(first["occurrences"][1]["reason"], "Reviewed.")
        self.assertEqual(first["occurrences"][1]["action"], dict(profile="app", target="app", batch=2))
        self.assertEqual([o["index"] for g in result["groups"] for o in g["occurrences"]], list(range(9)))
        self.assertIn("Profiles: driver (1), app (1)", render(result))
        del data["findings"][0]["action"]
        with self.assertRaisesRegex(ValueError, "occurrence 0"):
            group_cppcheck(data)
