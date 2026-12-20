"""Regression tests for source binding and effective diagnostics."""

import unittest
from pathlib import Path

from osa_k.analyzers.checkpatch.exceptions import (
    apply_exceptions,
    declare_layouts,
    effective_totals,
)
from osa_k.reporting.findings import Findings
from osa_k.analyzers.checkpatch.sources import patch_sources, source_exceptions

MARKER = "/* checkpatch-suppress-macro COMPLEX_MACRO ; expands to initializer entries */\n"


def apply(report, root, sources):
    policy = {"line_layouts": [], "macro_body_layouts": [], "max_line_length": 100}
    ledger = Findings("checkpatch")
    declare_layouts(ledger, policy)
    return apply_exceptions(report, root, sources, policy, ledger)


class EffectiveTotalsTest(unittest.TestCase):
    def test_exempt_and_active_inputs_get_independent_totals(self):
        native = (
            "EXEMPT:COMPLEX_MACRO: declaration\n"
            "total: 1 errors, 0 warnings, 0 checks, 3 lines checked\n"
            "NOTE: For some of the reported defects, checkpatch may be able to\n"
            "      mechanically convert to the typical style using --fix or --fix-inplace.\n"
            "src/a.h has style problems, please review.\n"
            "WARNING:SPACING: real finding\n"
            "#1: FILE: src/b.c:1:\n+int  value;\n"
            "total: 0 errors, 1 warnings, 0 checks, 1 lines checked\n"
            "src/b.c has style problems, please review.\n"
        )
        effective = effective_totals(native)
        self.assertIn("0 errors, 0 warnings, 0 checks; 1 exempt diagnostics", effective)
        self.assertIn("0 errors, 1 warnings, 0 checks; 0 exempt diagnostics", effective)
        self.assertIn("WARNING:SPACING: real finding\n#1: FILE: src/b.c:1:", effective)
        self.assertNotIn("has style problems", effective)
        self.assertNotIn("--fix", effective)
        self.assertIn("total (before exemptions): 1 errors", effective)

    def test_unknown_tool_output_is_not_removed(self):
        self.assertEqual(
            effective_totals("unexpected checker failure\n"), "unexpected checker failure\n"
        )


class SourceExceptionsTest(unittest.TestCase):
    def test_explicit_scopes_use_the_cppcheck_comment_convention(self):
        source = (
            "/* checkpatch-suppress-file CAMELCASE ; Upstream ABI names. */\n"
            "/* checkpatch-suppress-macro COMPLEX_MACRO ; Initializer entries. */\n"
            "#define ENTRIES ONE, \\\n"
            "    TWO\n"
            "/* checkpatch-suppress-begin LONG_LINE ; Aligned table. */\n"
            "struct entry table[] = {\n    { 1 },\n};\n"
            "/* checkpatch-suppress-end LONG_LINE */\n"
            "/* checkpatch-suppress VOLATILE ; Signal handler flag. */\n"
            "volatile int flag;\n"
        )
        entries = source_exceptions(source, "src/a.h")
        self.assertEqual([entry["scope"] for entry in entries], ["file", "macro", "block", "line"])
        self.assertEqual(
            [(entry["line"], entry["end_line"]) for entry in entries],
            [(1, 11), (3, 4), (6, 8), (11, 11)],
        )
        self.assertEqual(entries[2]["end_comment_line"], 9)

    def test_explicit_range_cannot_accept_missing_or_truncated_context(self):
        begin = "/* checkpatch-suppress-begin LONG_LINE ; Aligned table. */\n"
        end = "/* checkpatch-suppress-end LONG_LINE */\n"
        for source in (
            end,
            begin + "int a;\n",
            begin + end + "int a;\n",
            begin + "int a;\n\0\nint b;\n" + end,
            begin + "int a;\n" + begin + "int b;\n" + end,
        ):
            with self.subTest(source=source), self.assertRaises(ValueError):
                source_exceptions(source, "src/a.c")

    def test_plain_suppression_does_not_implicitly_expand_to_a_macro(self):
        source = (
            "/* checkpatch-suppress SPACING ; Token expression. */\n#define EXPR \\\n    ONE+TWO\n"
        )
        (entry,) = source_exceptions(source, "src/a.h")
        self.assertEqual((entry["scope"], entry["line"], entry["end_line"]), ("line", 2, 2))

    def test_binds_one_whole_macro_after_movement(self):
        source = MARKER + "#define FIRST \\\n\tONE, \\\n\tTWO\n#define SECOND THREE, FOUR\n"
        for prefix in ("", "/* Moved. */\n\n"):
            (entry,) = source_exceptions(prefix + source, "src/moved.h")
            offset = prefix.count("\n")
            self.assertEqual(
                (entry["macro"], entry["line"], entry["end_line"]),
                ("FIRST", 2 + offset, 4 + offset),
            )
            self.assertEqual(entry["reason"], "expands to initializer entries")

    def test_complex_macro_block_requires_definitions(self):
        begin = "/* checkpatch-suppress-begin COMPLEX_MACRO ; related initializers */\n"
        end = "/* checkpatch-suppress-end COMPLEX_MACRO */\n"
        body = "#define FIRST ONE, \\\n TWO\n\n/* More entries. */\n#define OTHER THREE, FOUR\n"
        (entry,) = source_exceptions(begin + body + end, "sample.h")
        self.assertEqual((entry["scope"], entry["line"], entry["end_line"]), ("block", 2, 6))
        for invalid in ("int value;\n", body + "int value;\n", "/* No definition. */\n"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                source_exceptions(begin + invalid + end, "sample.h")

    def test_literals_are_not_exception_comments(self):
        source = 'const char *s = "' + MARKER.strip() + '";\n#define FIRST ONE, TWO\n'
        self.assertEqual(source_exceptions(source, "src/sample.c"), [])

    def test_rejects_invalid_or_detached_markers(self):
        for source in (
            MARKER.replace("COMPLEX_MACRO", "spacing") + "#define FIRST ONE, TWO\n",
            MARKER.replace("expands to initializer entries", " ") + "#define FIRST ONE, TWO\n",
            "/* CHECKPATCH: ignore COMPLEX_MACRO -- old */\n#define FIRST ONE, TWO\n",
            MARKER + "int value;\n#define FIRST ONE, TWO\n",
            "int value; " + MARKER + "#define FIRST ONE, TWO\n",
            "#define OUTER \\\n" + MARKER + "#define FIRST ONE, TWO\n",
            "/* checkpatch-suppress-macro COMPLEX_MACRO ; unfinished\n",
            MARKER + "/* #define FIRST ONE, TWO */\n",
            MARKER + "#define FIRST ONE, \\",
            MARKER,
        ):
            with self.subTest(source=source), self.assertRaises(ValueError):
                source_exceptions(source, "src/sample.c")

    def test_spelling_carets_are_not_quoted_source(self):
        source = ("/* checkpatch-suppress TYPO_SPELLING ; upstream title */\n"
                  "/* Title\n * refering to it\n */\n")
        report = (b"CHECK:TYPO_SPELLING: diagnostic\n#1: FILE: src/a.h:3:\n"
                  b"+ * refering to it\n    ^^^^^^^^\n\n"
                  b"total: 0 errors, 0 warnings, 1 checks, 4 lines checked\n")
        for text, expected in ((source, True), (source.replace("refering", "other"), False)):
            _, exempt, _ = apply(report, Path("/repo"), {"src/a.h": text})
            self.assertEqual(bool(exempt), expected)

    def test_next_line_does_not_exempt_a_neighbour_or_another_rule(self):
        source = (
            "/* checkpatch-suppress VOLATILE ; signal handler flag */\n"
            "volatile int flag;\nvolatile int other;\n"
        )

        def report(rule, line, code):
            return (
                f"WARNING:{rule}: diagnostic\n#1: FILE: src/a.c:{line}:\n"
                f"+{code}\n\ntotal: 0 errors, 1 warnings, 0 checks, 3 lines checked\n"
            ).encode()

        for rule, line, code, expected in (
            ("VOLATILE", 2, "volatile int flag;", True),
            ("VOLATILE", 3, "volatile int other;", False),
            ("SPACING", 2, "volatile int flag;", False),
            ("VOLATILE", 2, "volatile int changed;", False),
        ):
            with self.subTest(rule=rule, line=line, code=code):
                selected, exempt, accounted = apply(
                    report(rule, line, code), Path("/repo"), {"src/a.c": source}
                )
                self.assertEqual(accounted, expected)
                self.assertEqual(bool(exempt), expected)
                self.assertEqual(b"EXEMPT:" in selected, expected)

    def test_stacked_rules_bind_the_same_complete_macro(self):
        source = (
            MARKER + "/* checkpatch-suppress-macro SPACING ; operator tokens */\n"
            "#define FIRST \\\n\tONE, TWO\n#define SECOND THREE, FOUR\n"
        )
        entries = source_exceptions(source, "src/a.h")
        self.assertEqual([entry["rule"] for entry in entries], ["COMPLEX_MACRO", "SPACING"])
        self.assertTrue(all(entry["line"] == 3 and entry["end_line"] == 4 for entry in entries))

    def test_column_marker_is_not_source_context(self):
        code = "struct node __rcu *node;\n"
        source = "/* checkpatch-suppress SPACING ; Attribute syntax. */\n" + code
        for marker in ("", "     ^\n", " \t         ^\n"):
            with self.subTest(marker=marker):
                report = (
                    "CHECK:SPACING: diagnostic\n#2: FILE: src/a.c:2:\n+"
                    + code
                    + marker
                    + "\ntotal: 0 errors, 0 warnings, 1 checks, "
                    "2 lines checked\n"
                ).encode()
                selected, exempt, accounted = apply(report, Path("/repo"), {"src/a.c": source})
                self.assertTrue(accounted)
                self.assertEqual(exempt, {"SPACING": 1})
                self.assertIn(("+" + code + marker).encode(), selected)
                for invalid in (source.replace("*node", "*other"), "/* No exception. */\n" + code):
                    self.assertFalse(apply(report, Path("/repo"), {"src/a.c": invalid})[2])

    def test_context_rules_verify_both_source_lines(self):
        source = (
            "int count;\n/* checkpatch-suppress LINE_SPACING ; declaration */\nDECLARE(value);\n"
        )
        report = (
            "WARNING:LINE_SPACING: diagnostic\n#3: FILE: src/a.c:3:\n"
            "+/* checkpatch-suppress LINE_SPACING ; declaration */\n"
            "+DECLARE(value);\n\ntotal: 0 errors, 1 warnings, 0 checks, 3 lines checked\n"
        )
        self.assertTrue(apply(report.encode(), Path("/repo"), {"src/a.c": source})[2])
        stale = report.replace("+DECLARE(value)", "+DECLARE(other)").encode()
        self.assertFalse(apply(stale, Path("/repo"), {"src/a.c": source})[2])

    def test_patch_keeps_new_side_locations_and_removes_deleted_markers(self):
        patch = (
            "diff --git a/src/a.h b/src/a.h\n--- a/src/a.h\n+++ b/src/a.h\n"
            "@@ -8,2 +8,3 @@\n-"
            + MARKER
            + "+"
            + MARKER
            + "+#define FIRST ONE, TWO\n #define SECOND THREE, FOUR\n"
        ).encode()
        sources = patch_sources(patch)
        (entry,) = source_exceptions(sources["src/a.h"], "src/a.h")
        self.assertEqual((entry["comment_line"], entry["line"]), (8, 9))
        removed = patch.replace(("+" + MARKER).encode(), b"")
        self.assertEqual(source_exceptions(patch_sources(removed)["src/a.h"], "src/a.h"), [])

    def test_file_exception_requires_a_complete_header_and_reports_its_scope(self):
        marker = "/* checkpatch-suppress-file CAMELCASE ; mirror upstream names */\n"
        source = "/* License. */\n" + marker + "#ifndef A_H\nint inputSize;\n#endif\n"
        (entry,) = source_exceptions(source, "src/a.h")
        self.assertEqual(
            (entry["scope"], entry["target"], entry["line"], entry["end_line"]),
            ("file", "src/a.h", 1, 5),
        )
        for prefix in ("int preceding;\n", "#ifndef A_H\n", "\0\n"):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                source_exceptions(prefix + marker + "int inputSize;\n", "src/a.h")

    def test_scoped_exceptions_do_not_leak_to_other_rules_files_or_blocks(self):
        for action in ("file", "begin"):
            source = (
                f"/* checkpatch-suppress-{action} LONG_LINE ; aligned rows */\n"
                "struct item {\n    int field;\n};\n"
                + ("/* checkpatch-suppress-end LONG_LINE */\n" if action == "begin" else "\n")
                + "int neighbour;\n"
            )
            for rule, path, line, quoted, expected in (
                ("LONG_LINE", "src/a.h", 3, "    int field;", True),
                ("LONG_LINE_COMMENT", "src/a.h", 3, "    int field;", False),
                ("LONG_LINE", "src/other.h", 3, "    int field;", False),
                ("LONG_LINE", "src/a.h", 3, "    int changed;", False),
                ("LONG_LINE", "src/a.h", 6, "int neighbour;", action == "file"),
            ):
                report = (
                    f"CHECK:{rule}: diagnostic\n#1: FILE: {path}:{line}:\n"
                    f"+{quoted}\n\ntotal: 0 errors, 0 warnings, 1 checks, 5 lines checked\n"
                )
                with self.subTest(action=action, rule=rule, path=path, line=line):
                    selected, _, accounted = apply(
                        report.encode(), Path("/repo"), {"src/a.h": source}
                    )
                    self.assertEqual(accounted, expected)
                    self.assertEqual(b"EXEMPT:" in selected, expected)

    def test_stacked_block_rules_and_incomplete_patch_context(self):
        markers = (
            "/* checkpatch-suppress-begin LONG_LINE ; aligned rows */\n"
            "/* checkpatch-suppress-begin LONG_LINE_COMMENT ; field descriptions */\n"
        )
        end = "/* checkpatch-suppress-end LONG_LINE */\n/* checkpatch-suppress-end LONG_LINE_COMMENT */\n"
        entries = source_exceptions(markers + "struct item {\nint field;\n};\n" + end, "src/a.h")
        self.assertEqual([(e["line"], e["end_line"]) for e in entries], [(3, 5), (3, 6)])
        patch = (
            "diff --git a/src/a.h b/src/a.h\n--- a/src/a.h\n+++ b/src/a.h\n"
            "@@ -1,2 +1,3 @@\n+" + markers.splitlines()[0] + "\n struct item {\n int field;\n"
        ).encode()
        with self.assertRaisesRegex(ValueError, "unterminated"):
            source_exceptions(patch_sources(patch)["src/a.h"], "src/a.h")
