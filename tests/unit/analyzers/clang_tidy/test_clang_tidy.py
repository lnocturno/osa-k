"""Report completeness and native suppression regressions, without building the module."""

import concurrent.futures
import json
import tempfile
import threading
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from osa_k.analyzers.clang_common.execution import verify_records
from osa_k.analyzers.clang_tidy.commands import arguments
from osa_k.analyzers.clang_tidy.diagnostics import classify, findings, source_bytes
from osa_k.analyzers.clang_tidy.driver import check, finish
from osa_k.analyzers.clang_tidy.exceptions import source_exceptions
from osa_k.analyzers.clang_tidy.report import summary
from osa_k.reporting.result import AnalysisResult
from tests.fixtures.project import KIT, project


class ClangTidyTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="clang-tidy-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "a.c"
        self.source.write_text("int f(void) { return 0; }\n")
        self.entry = {"directory": str(self.root), "file": str(self.source),
                      "original": ["gcc", "-c", str(self.source)],
                      "arguments": [str(self.source)], "removed": []}
        self.config = self.root / "config.json"
        self.config.write_text("{}")
        self.records = self.root / "inputs"
        self.records.mkdir()
        self.export = self.root / "diagnostics.yaml"
        self.tool = self.root / "clang-tidy"
        self.addCleanup(source_bytes.cache_clear)

    def fake_tool(self, *, status=0, profile=True):
        self.tool.write_text("#!/usr/bin/env python3\n" + f"""
import json, pathlib, sys
source = pathlib.Path(sys.argv[5])
directory = pathlib.Path(sys.argv[4].split('=', 1)[1])
if {profile!r}:
    directory.mkdir()
    (directory / 'native.json').write_text(json.dumps({{
        'file': str(source), 'profile': {{'time.clang-tidy.test.wall': 1}}}}))
sys.exit({status})
""")
        self.tool.chmod(0o755)

    def diagnostic(self, *, level="Warning", checker="bugprone-sizeof-expression"):
        return {"DiagnosticName": checker, "Level": level,
                "BuildDirectory": str(self.root), "DiagnosticMessage": {
                    "FilePath": str(self.source), "FileOffset": 0,
                    "Message": "suspicious sizeof", "Replacements": []}}

    def write_export(self, diagnostic):
        self.export.write_text(json.dumps({"MainSourceFile": str(self.source),
                                          "Diagnostics": [diagnostic]}))

    def test_raw_and_exported_findings_must_agree(self):
        diagnostic = self.diagnostic()
        self.write_export(diagnostic)
        raw = f"{self.source}:1:1: warning: suspicious sizeof [bugprone-sizeof-expression]\n"
        self.assertEqual(len(findings(self.export, raw, self.entry)), 1)
        for text in ("", raw * 2, raw + "warning: lost report\n", raw + "LLVM ERROR: broken\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                findings(self.export, text, self.entry)

    def test_frontend_error_never_becomes_an_external_finding(self):
        self.write_export(self.diagnostic(level="Error", checker="clang-diagnostic-error"))
        with self.assertRaisesRegex(ValueError, "Frontend/tool"):
            findings(self.export, "", self.entry)

    def test_malformed_yaml_fails_closed(self):
        self.export.write_text("Diagnostics: [\n")
        with self.assertRaisesRegex(ValueError, "Invalid YAML"):
            findings(self.export, "", self.entry)

    def test_notes_require_string_messages_with_or_without_a_location(self):
        raw = f"{self.source}:1:1: warning: suspicious sizeof [bugprone-sizeof-expression]\n"
        for path in ("", str(self.source)):
            for value in (None, 42):
                with self.subTest(path=path, message=value):
                    note = dict(FilePath=path, FileOffset=0, Message=value)
                    self.write_export(dict(self.diagnostic(), Notes=[note]))
                    with self.assertRaisesRegex(ValueError, "clang-tidy note message"):
                        findings(self.export, raw, self.entry)

    def test_export_requires_a_source_path_even_without_diagnostics(self):
        for data in ({}, {"MainSourceFile": [str(self.source)]}, {"MainSourceFile": None}):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "invalid clang-tidy"):
                self.export.write_text(json.dumps({**data, "Diagnostics": []}))
                findings(self.export, "", self.entry)

    def test_summary_keeps_active_occurrence_across_compiler_policies(self):
        diagnostic = {"file": str(self.source), "offset": 0, "line": 1, "column": 1,
                      "checker": "clang-diagnostic-sign-compare", "message": "comparison"}
        records = [{"state": "complete", "findings": [dict(diagnostic, disposition=state)]}
                   for state in ("active", "compiler compatibility")]
        result = {"state": "findings", "status": 1, "selected": [str(self.source)] * 2,
                  "excluded": [], "unconfigured": [], "failures": [], "directory": self.root}
        report = summary(project(), result, records)
        self.assertIn("Active findings: 1 unique", report)
        self.assertIn("Non-blocking policy matches: 0 unique", report)

    def test_absent_export_is_clean_only_with_native_completion(self):
        self.fake_tool()
        row = check(project(), 0, self.entry, self.records, str(self.tool),
                    self.config, threading.Event())
        self.assertEqual(row["state"], "complete")
        self.assertEqual(row["findings"], [])
        verify_records(self.records, [self.entry], label="clang-tidy")
        self.fake_tool(profile=False)
        row = check(project(), 1, self.entry, self.records, str(self.tool),
                    self.config, threading.Event())
        self.assertEqual(row["state"], "failed")
        self.assertIn("native check profile", row["failures"][0])

    def test_checker_failure_and_unfinished_records_fail_independently(self):
        self.fake_tool(status=7)
        row = check(project(), 0, self.entry, self.records, str(self.tool),
                    self.config, threading.Event())
        self.assertEqual(row["status"], 7)
        with self.assertRaises(ValueError):
            verify_records(self.records, [self.entry], label="clang-tidy")
        row.update(state="started", status=None)
        (self.records / "00000.json").write_text(json.dumps(row))
        with self.assertRaises(ValueError):
            verify_records(self.records, [self.entry], label="clang-tidy")

    def test_separate_records_for_parallel_commands_and_fresh_run(self):
        self.fake_tool()
        ctx = project()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            rows = list(pool.map(lambda index: check(ctx, index, dict(self.entry), self.records,
                                                    str(self.tool), self.config, threading.Event()),
                                 (0, 1)))
        self.assertEqual([row["state"] for row in rows], ["complete", "complete"])
        verify_records(self.records, [self.entry, self.entry], label="clang-tidy")
        fresh = self.root / "fresh"
        fresh.mkdir()
        with self.assertRaisesRegex(ValueError, "0/1"):
            verify_records(fresh, [self.entry], label="clang-tidy")

    def test_interruption_leaves_failed_record(self):
        self.fake_tool()
        cancelled = threading.Event()
        cancelled.set()
        row = check(project(), 0, self.entry, self.records, str(self.tool), self.config, cancelled)
        self.assertEqual(row["state"], "failed")
        self.assertIsNone(row["status"])
        self.assertTrue((self.records / "00000.json").is_file())

    def test_kernel_location_does_not_exclude_module_call_sites(self):
        kernel = self.root / "kernel"
        rows = [{"file": str(kernel / "a.h")}, {"file": str(self.source)}]
        user = {"findings": [dict(rows[0])], "kernel_roots": []}
        classify([{"findings": rows, "kernel_roots": [str(kernel)]}, user], {
            "external_diagnostics": [{"origin": "kernel", "reason": "external dependency"}],
            "compiler_warnings": [], "macro_exceptions": []}, self.root)
        self.assertEqual([row["disposition"] for row in rows], ["kernel", "active"])
        self.assertEqual(user["findings"][0]["disposition"], "active")

    def test_macro_exception_requires_exact_rule_message_and_kernel_definition(self):
        kernel = self.root / "kernel"
        rule = {"id": "bugprone-sizeof-expression", "message": "pointer sizeof",
                "origin": "kernel", "macro": "__native_word", "file": "include/linux/compiler_types.h",
                "source_pattern": r"READ_ONCE\s*\(",
                "reason": "native word type test"}
        self.source.write_text("READ_ONCE(p); sizeof(p);\n")
        note = {"file": str(kernel / rule["file"]),
                "message": "expanded from macro '__native_word'"}
        base = {"file": str(self.source), "offset": 0,
                "checker": rule["id"], "message": rule["message"],
                "notes": [note]}
        rows = [dict(base), dict(base, checker="bugprone-branch-clone"),
                dict(base, message="sizeof a division"), dict(base, notes=[]),
                dict(base, notes=[dict(note, file=str(self.root / rule["file"]))]),
                dict(base, offset=14), dict(base, notes=[dict(note, file=None)]),
                dict(base, notes=[dict(note, file=None), note])]
        classify([{"findings": rows, "kernel_roots": [str(kernel)]}], {"external_diagnostics": [], "compiler_warnings": [],
                                        "macro_exceptions": [rule]}, self.root)
        self.assertEqual([row["disposition"] for row in rows],
                         ["kernel macro", "active", "active", "active", "active", "active", "active", "kernel macro"])

    def test_assignment_exception_requires_the_operator_in_the_final_expansion(self):
        kernel = self.root / "kernel"
        kernel.mkdir()
        header = kernel / "test.h"
        header.write_bytes(b"#define READ(x) (tmp = (x))")
        rule = dict(id="bugprone-assignment-in-if-condition", message="assignment", origin="kernel",
                    macro="READ", file="test.h", reason="Save the result")
        note = dict(file=str(header), message="expanded from macro 'READ'", offset=header.read_bytes().index(b"="))
        argument = dict(note, offset=header.read_bytes().rindex(b"x"))
        nested = dict(note, message="expanded from macro 'OTHER'")
        rows = [dict(file=str(self.source), checker=rule["id"], message=rule["message"],
                     notes=notes)
                for notes in ([note], [argument], [note, nested], [], [dict(note, file=str(self.source))])]
        policy = dict(external_diagnostics=[], compiler_warnings=[], macro_exceptions=[rule])
        classify([dict(kernel_roots=[str(kernel)], findings=rows)], policy, self.root)
        self.assertEqual([row["disposition"] for row in rows], ["kernel macro", "active", "active", "active", "active"])

    def test_assignment_requires_the_original_final_location_and_matching_caller(self):
        header = self.root / "actual.h"
        header.write_bytes(b"#define READ(x) (tmp = (x))")
        alias = self.root / "read.h"
        alias.symlink_to(header.name)
        self.source.write_text("WRAP(a); OTHER(a);")
        rule = dict(id="bugprone-assignment-in-if-condition", message="assignment", origin="project",
                    macro="READ", file="read.h", reason="Save the result", source_pattern=r"WRAP\(")
        policy = dict(external_diagnostics=[], compiler_warnings=[], macro_exceptions=[rule], anchors=[])
        note = dict(FilePath=str(alias), FileOffset=header.read_bytes().index(b"="),
                    Message="expanded from macro 'READ'")
        unlocated = dict(FilePath="", FileOffset=0, Message="expanded from macro 'OTHER'")
        diagnostic = self.diagnostic(checker=rule["id"])
        diagnostic["DiagnosticMessage"]["Message"] = rule["message"]
        log = f"{self.source}:1:1: warning: assignment [{rule['id']}]\n"
        ctx = project(self.root, "clang-tidy", policy)
        records = []
        for offset, notes in ((0, [note]), (9, [note]), (0, [note, unlocated]), (0, [unlocated, note])):
            diagnostic["DiagnosticMessage"]["FileOffset"] = offset
            self.write_export(dict(diagnostic, Notes=notes))
            records.append(dict(self.entry, command_index=len(records), target="driver", kind="kernel",
                                kernel_roots=[], findings=findings(self.export, log, self.entry)))
        self.assertEqual(finish(ctx, {}, records), 2)
        data = ctx.findings.record(AnalysisResult.assessed("clang-tidy", 1, findings=2))
        Draft202012Validator(json.loads((KIT / "schemas/findings.schema.json").read_bytes())).validate(data)
        wrapper, other = data["findings"]
        self.assertFalse(other["suppressed"])
        plain, last, first = wrapper["occurrences"]
        self.assertEqual([item["suppressed"] for item in (plain, last, first)], [True, False, True])
        located, = plain["notes"]
        self.assertEqual((located["file"], located["offset"]), ("actual.h", note["FileOffset"]))
        missing = dict(message=unlocated["Message"], file=None, offset=None, line=None, column=None)
        self.assertEqual(last["notes"], [located, missing])
        self.assertEqual(first["notes"], [missing, located])

    def test_project_macro_alias_cannot_escape_the_declared_tree(self):
        project = self.root / "proj"
        project.mkdir()
        header = self.root / "outside.h"
        header.write_bytes(b"#define READ(x) (tmp = (x))")
        (project / "read.h").symlink_to(header)
        rule = dict(id="bugprone-assignment-in-if-condition", message="assignment", origin="project",
                    macro="READ", file="read.h", reason="Save the result")
        note = dict(file=str(header), message="expanded from macro 'READ'", offset=header.read_bytes().index(b"="))
        row = dict(file=str(project / "unit.c"), checker=rule["id"], message=rule["message"],
                   notes=[note])
        policy = dict(external_diagnostics=[], compiler_warnings=[], macro_exceptions=[rule])
        classify([dict(kernel_roots=[], findings=[row])], policy, project)
        self.assertEqual(row["disposition"], "active")

    def test_compiler_compatibility_exception_requires_original_flag(self):
        rule = {"id": "clang-diagnostic-sign-compare", "requires_flag": "-Wno-sign-compare",
                "reason": "preserve the configured warning policy"}
        finding = {"file": str(self.source), "checker": rule["id"]}
        records = [dict(file=str(self.source), original=flags, findings=[dict(finding)], kernel_roots=[])
                   for flags in ([], [rule["requires_flag"]])]
        classify(records, {"external_diagnostics": [], "compiler_warnings": [rule],
                           "macro_exceptions": []}, self.root)
        self.assertEqual([row["findings"][0]["disposition"] for row in records],
                         ["active", "compiler compatibility"])

    def test_adapter_keeps_context_values_and_unknown_options(self):
        entry = dict(self.entry, arguments=["-D", "-Werror", "-Werror", "-Wfuture-option",
                                           "-Werror=implicit-int", "-Wvla-larger-than=1",
                                           str(self.source)])
        args = arguments(entry)
        self.assertEqual(args[:4], ["-D", "-Werror", "-Wfuture-option", "-Werror=implicit-int"])
        self.assertNotIn(str(self.source), args)
        self.assertEqual(len(entry["removed"]), 2)

    def test_native_comments_require_exact_enabled_checks_and_reasons(self):
        checker = "bugprone-sizeof-expression"
        source = f"// NOLINTBEGIN({checker}) ; byte representation contract\nint x;\n" \
                 f"// NOLINTEND({checker})\n"
        rows = source_exceptions(source, "a.c", [checker])
        self.assertEqual((rows[0]["line"], rows[0]["end_line"]), (1, 3))
        compiler_check = "clang-diagnostic-default-const-init-var-unsafe"
        source = source.replace(checker, compiler_check)
        rows = source_exceptions(source, "a.c", [checker])
        self.assertEqual(rows[0]["rule"], compiler_check)
        for text in ("// NOLINT\nint x;", f"// NOLINT({checker})\nint x;",
                     f"// NOLINTNEXTLINE({checker}) ; reason",
                     source.replace("NOLINTEND", "NOLINTBEGIN"),
                     "// NOLINT(clang-diagnostic-error) ; forbidden\nint x;"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                source_exceptions(text, "a.c", [checker])


if __name__ == "__main__":
    unittest.main()
