"""Check presentation without changing native findings or analyzer status rules."""

import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from tests.fixtures.project import load, project

from osa_k.analyzers.checkpatch.report import summary as checkpatch_summary
from osa_k.reporting.result import AnalysisResult, Coverage
from tests.fixtures.cppcheck import classify as diagnostics
from osa_k.analyzers.cppcheck.inputs import accepts_target
from osa_k.analyzers.cppcheck.assessment import assess_run
from osa_k.analyzers.cppcheck.report import native_diagnostics, report
from osa_k.reporting.policy import exception_lines
from osa_k.reporting.verify import measurements
from osa_k.reporting.reports import Reports, build_diagnostics, report_section


def display(text, rules=(), *, advice=False):
    ctx = project()
    batch = dict(profile="module", batch=1, build_target="driver", advisory_rules=list(rules))
    diagnostics(ctx, text, rules, result=batch)
    with patch.object(ctx.process, "verbose", return_value=True):
        active, details = native_diagnostics(ctx, {"profiles": [batch], "findings": 0})
    return "\n".join(details if advice else active)


class ReportingTest(unittest.TestCase):
    def test_slowest_operations_preserve_tie_order_and_phase_totals(self):
        timing = dict(workers=dict(wall_seconds=4, cpu_seconds=6), rules=[
            dict(rule=name, wall_seconds=duration, group_seconds=[duration])
            for name, duration in zip("abcd", (1, 2, 2, 3), strict=True)])
        phases, tasks = measurements(timing)
        self.assertEqual(phases, {"workers": timing["workers"]})
        self.assertEqual([task["name"] for task in tasks], ["d", "b", "c"])
        self.assertEqual(len(timing["rules"]), 4)

    def test_checkpatch_always_keeps_native_active_context(self):
        active = ("WARNING:SPACING: real finding\n#1: FILE: src/unit.c:1:\n"
                  "+int  value;\n\n")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            effective = root / "effective.log"
            effective.write_text("EXEMPT:CAMELCASE: approved finding\n"
                                 "#9: FILE: src/unit.c:9:\n\n" + active)
            with patch.object(Reports, "report_summary") as publish, \
                    patch.dict(os.environ, V="0"):
                result = AnalysisResult.assessed("checkpatch", 1, findings=1, coverage=Coverage("patch", 1, 1))
                rows = [dict(severity="check", rule="CAMELCASE", suppressed=True),
                        dict(severity="warning", rule="SPACING", suppressed=False)]
                checkpatch_summary(load("checkpatch"), Reports(root, root / "summary"), effective, rows,
                                   result, "diff", ("Changed", 95, 95))
            text = publish.call_args.args[0]
            self.assertIn("Completed patches: 1/1", text)
            self.assertIn("Selected source files: 95", text)
            self.assertIn(active.rstrip(), text)
            self.assertNotIn("#9: FILE:", text)
            self.assertIn("Non-blocking diagnostics: 1", text)
            self.assertLess(text.index("Active diagnostics"), text.index("Coverage and completion"))

    def test_native_diagnostic_notes_move_with_their_warning(self):
        text = (
            "a.c:1: style: simplify [variableScope]\n"
            "a.c:2: warning: uninitialized [uninitvar]\n"
            "a.c:3: note: declaration\n"
            "nofile:0: information: Active checkers: 120/189 [checkersReport]\n"
            "unknown tool message\n"
        )
        result = display(text)
        self.assertLess(result.index("warning:"), result.index("style:"))
        self.assertIn("a.c:2: warning: uninitialized [uninitvar]\na.c:3: note: declaration", result)
        self.assertIn("unknown tool message", result)
        self.assertNotIn("[checkersReport]", result)
        self.assertEqual(diagnostics(project(), text)[0]["warning"], 1)

    def test_compact_diagnostics_keep_findings_notes_and_unknown_tool_output(self):
        text = (
            "a.c:1: warning: uninitialized [uninitvar]\n"
            "a.c:2: note: declaration\n"
            "worker stopped unexpectedly\n"
            "a.c:3: error: invalid syntax [syntaxError]\n"
            "a.c:4: note: parser context\n"
        )
        result = display(text)
        self.assertIn("uninitvar", result)
        self.assertIn("declaration", result)
        self.assertIn("worker stopped unexpectedly", result)
        self.assertIn("invalid syntax [syntaxError]\na.c:4: note: parser context", result)
        self.assertIn("uninitvar", display(text))

    def test_userspace_context_selection_respects_source_and_shared_header_scope(self):
        settings = {"roots": ["userspace/reader"], "shared_headers": ["userspace/include"]}
        ctx = project()
        self.assertTrue(accepts_target(ctx, settings, None))
        for name, expected in (("userspace/reader/main.c", True),
                               ("userspace/include/shared.h", True),
                               ("src/core/request.c", False),
                               ("userspace/writer/main.c", False)):
            self.assertEqual(accepts_target(ctx, settings, ctx.root / name), expected)

    def test_header_omissions_are_reported_separately_from_source_findings(self):
        row = {"profile": "module", "state": "complete", "mode": "configured",
               "findings": 1, "counts": {"information": 1, "style": 1},
               "diagnostics": [
                   {"severity": "information", "id": "missingIncludeSystem", "count": 1,
                    "advisory": 1},
                   {"severity": "style", "id": "constParameterCallback", "count": 1,
                    "advisory": 0}],
               "coverage_groups": {"Kernel headers are omitted. Kbuild validates types.": 1},
               "advisory_rules": [
                   {"id": "missingIncludeSystem", "reason": "External header body omitted."}]}
        result = {"profiles": [row], "failures": [], "status": 1,
                  "outcome": "findings", "inline_exceptions": []}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(Reports, "report_summary") as summary:
            data, counts, outcome = assess_run(result)
            report(project(Path(directory)), data, counts)
        text = summary.call_args.args[0]
        self.assertIn("Coverage notices: 1", text)
        self.assertIn("Non-blocking diagnostics: 0", text)
        self.assertIn("module: 1 - Kernel headers are omitted.", text)
        self.assertIn("an omitted header is not an API model", text)
        self.assertEqual(outcome.findings, 1)
        self.assertNotIn("findings", result)

    def test_header_counts_follow_matched_rules_not_header_name_guesses(self):
        text = ("unit.c:1: information: Include file: <known.h> not found. [missingIncludeSystem]\n"
                "unit.c:2: information: Include file: <unknown.h> not found. "
                "[missingIncludeSystem]\n")
        rules = [{"id": "missingIncludeSystem", "file": "unit.c", "line": 1,
                  "header": "known.h", "reason": "Reviewed external header group."}]
        groups = Counter()
        _, _, _, advice, _ = diagnostics(project(), text, rules, coverage_groups=groups)
        self.assertEqual(advice["information", "missingIncludeSystem"], 1)
        self.assertEqual(groups, {"Reviewed external header group.": 1})
        active = display(text, rules)
        self.assertNotIn("<known.h>", active)
        self.assertIn("unit.c:2: information: Include file: <unknown.h>", active)
        details = display(text, rules, advice=True)
        self.assertIn("<known.h>", details)
        self.assertNotIn("<unknown.h>", details)

    def test_active_rendering_uses_exact_unmatched_suppression_locations(self):
        text = ("unit.c:1: information: Unmatched suppression: unusedFunction "
                "[unmatchedSuppression]\nunit.c:2: note: approved declaration\n"
                "unit.c:3: information: Unmatched suppression: unusedFunction "
                "[unmatchedSuppression]\nunit.c:4: note: unreviewed declaration\n"
                "unit.c:1: error: Unmatched suppression: unusedFunction "
                "[unmatchedSuppression]\n")
        rules = [{"id": "unmatchedSuppression", "file": "unit.c", "line": 1,
                  "unmatched_id": "unusedFunction", "reason": "Fixture."}]
        result = display(text, rules)
        self.assertNotIn("approved declaration", result)
        self.assertIn("unit.c:3: information:", result)
        self.assertIn("unit.c:4: note: unreviewed declaration", result)
        self.assertIn("unit.c:1: error:", result)
        self.assertEqual(diagnostics(project(), text, rules)[3],
                         {("information", "unmatchedSuppression"): 1})

    def test_report_sections_preserve_diagnostic_context_and_exceptions(self):
        lines = ["unit.c:5: warning: active", "    related declaration"]
        self.assertEqual(report_section("Active diagnostics", lines),
                         "\n--- Active diagnostics ---\nunit.c:5: warning: active\n    related declaration\n")
        self.assertEqual(report_section("Exception details", "reason\n"),
                         "\n--- Exception details ---\nreason\n")

    def test_environment_warning_and_linker_failure_keep_context(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "build.log"
            path.write_text(
                "  CC module.o\nwarning: pahole version differs\n"
                "  The kernel was built with: 130\n  You are using: 132\n"
                "  CHECK module.c\nld: module.o: undefined reference to missing\n"
                "make: *** [module] Error 2\n")
            result = "\n".join(build_diagnostics(path))
            self.assertIn("warning: pahole version differs\n  The kernel was built with: 130",
                          result)
            self.assertIn("undefined reference to missing", result)
            self.assertIn("Error 2", result)
            self.assertNotIn("  CC module.o", result)
            self.assertNotIn("  CHECK module.c", result)

    def test_repeated_build_notices_keep_context_without_generator_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "build.log"
            notice = ("warning: pahole version differs\n"
                      "  The kernel was built with: 130\n  You are using: 132\n")
            path.write_text(notice + "  GEN compile_commands.json\n" + notice +
                            "  CC module.o\nwarning: another warning\n")
            result = "\n".join(build_diagnostics(path))
            self.assertEqual(result.count("warning: pahole"), 1)
            self.assertIn("Repeated 2 times", result)
            self.assertIn("The kernel was built with: 130\n  You are using: 132", result)
            self.assertIn("warning: another warning", result)
            self.assertNotIn("GEN", result)
            self.assertEqual(path.read_text().count("warning: pahole"), 2)

    def test_userspace_export_failure_is_visible_without_opening_an_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "build.log"
            log.write_text("Missing required build dependency.\n")
            text = "\n".join(build_diagnostics(log, failed=True))
            self.assertIn("Missing required build dependency.", text)
            self.assertIn("Build failure context:", text)

    def test_exception_inventory_distinguishes_outside_scope_comments(self):
        entries = [{"file": "src/compat/header.h", "line": 2, "comment_line": 1,
                    "source": "#include <linux/types.h>", "selected_by_policy": False}]
        result = "\n".join(exception_lines(entries))
        self.assertIn("0 in scope; 1 outside scope", result)
        self.assertIn("does not count matched diagnostics", result)

    def test_model_exceptions_are_not_counted_as_excluded_sources(self):
        entries = [
            {"file": "src/unit.c", "selected_by_policy": True},
            {"file": "src/vendor/unit.c", "selected_by_policy": False},
            {"file": "cppcheck/kernel.h", "selected_by_policy": False, "model": True},
        ]
        for entry in entries:
            entry.update(line=2, comment_line=1, source="declaration")
        result = "\n".join(exception_lines(entries))
        self.assertIn("3 declarations (1 in scope; 1 outside scope; 1 in integration models)",
                      result)
        self.assertIn("cppcheck/kernel.h:2 (integration model;", result)


if __name__ == "__main__":
    unittest.main()
