"""Protect the source exception inventory without reimplementing native matching."""

import unittest

from osa_k.analyzers.cppcheck.exceptions import (
    PROTECTED_IDS, source_exceptions, validate_ids,
)


class SourceExceptionsTest(unittest.TestCase):
    def parse(self, source):
        return source_exceptions(source, "src/sample.c")

    def test_native_inline_reason_and_symbol(self):
        entry, = self.parse(
            "/* cppcheck-suppress constParameterPointer symbolName=buf ; Writes via a page. */\n"
            "void write_buffer(char *buf);\n")
        self.assertEqual((entry["line"], entry["end_line"]), (2, 2))
        self.assertEqual(entry["symbol"], "buf")
        self.assertEqual(entry["reason"], "Writes via a page.")

    def test_inline_reason_does_not_fall_back_to_an_unrelated_comment(self):
        with self.assertRaisesRegex(ValueError, "requires a reason"):
            self.parse("/* Unrelated description. */\n"
                       "/* cppcheck-suppress unusedFunction ;  */\nvoid f(void);\n")

    def test_native_range_needs_a_matching_end(self):
        source = ("/* cppcheck-suppress-begin unusedFunction ; Optional debug API. */\n"
                  "void debug(void) {}\n"
                  "/* cppcheck-suppress-end unusedFunction */\nvoid outside(void) {}\n")
        entry, = self.parse(source)
        self.assertEqual((entry["line"], entry["end_line"]), (2, 2))
        with self.assertRaisesRegex(ValueError, "unterminated"):
            self.parse(source.replace("/* cppcheck-suppress-end unusedFunction */", ""))

    def test_line_macro_block_and_file_have_distinct_scopes(self):
        source = """/* File contract. */
/* cppcheck-suppress-file constParameterCallback ; File contract. */
/* The expansion exposes its writable backing store. */
/* cppcheck-suppress-macro constVariablePointer symbolName=buf ; Backing store. */
/* checkpatch-suppress-macro COMPLEX_MACRO ; declaration */
#define BUFFER char *buf = storage
/* Both lines belong to a multiline declaration. */
/* cppcheck-suppress-begin constParameterPointer symbolName=arg ; Multiline declaration. */
void callback(
    char *arg);
/* cppcheck-suppress-end constParameterPointer symbolName=arg */
/* A retained error contract. */
/* cppcheck-suppress knownConditionTrueFalse ; A retained error contract. */

/* A comment between the annotation and its target is native syntax. */
if (rc) return rc;
"""
        entries = self.parse(source)
        self.assertEqual([entry["scope"] for entry in entries],
                         ["file", "macro", "block", "line"])
        self.assertEqual([(entry["line"], entry["end_line"]) for entry in entries],
                         [(1, 16), (6, 6), (9, 10), (16, 16)])
        self.assertIn("expansions of BUFFER", entries[1]["target"])
        self.assertEqual(entries[1]["symbol"], "buf")
        self.assertEqual(entries[2]["end_comment_line"], 11)
        self.assertEqual(entries[3]["reason"], "A retained error contract.")

    def test_strings_are_not_suppressions(self):
        self.assertEqual(self.parse(
            'const char *s = "/* cppcheck-suppress syntaxError */";\n'), [])

    def test_standalone_contract_can_fit_on_one_line(self):
        source = ("/* Caller supplies a mutable buffer. */\n"
                  "/* cppcheck-suppress constParameterPointer */\nvoid f(char *arg);\n")
        self.assertEqual(self.parse(source)[0]["reason"], "Caller supplies a mutable buffer.")
        for prefix in ("int value; ", "// ", "/* unrelated */ "):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                self.parse(prefix + source)

    def test_unrelated_comment_cannot_supply_a_missing_reason(self):
        with self.assertRaisesRegex(ValueError, "requires a reason"):
            self.parse("/* Previous declaration. */\n\n"
                       "/* cppcheck-suppress constParameterPointer */\nvoid f(char *arg);\n")

    def test_malformed_or_overbroad_annotations_fail(self):
        examples = [
            "/* cppcheck-suppress unusedFunction */\nvoid f(void);\n",
            "/* Reason. */\n/* cppcheck-suppress * */\nvoid f(void);\n",
            "/* Reason. */\n// cppcheck-suppress unusedFunction\nvoid f(void);\n",
            "/* cppcheck-suppress-begin unusedFunction ; Reason. */\nvoid f(void);\n",
            "/* cppcheck-suppress-end unusedFunction */\n",
            "/* cppcheck-suppress-macro unusedFunction ; Reason. */\nvoid f(void);\n",
            "int code;\n/* cppcheck-suppress-file unusedFunction ; Reason. */\nint end;\n",
            "/* cppcheck-suppress unusedFunction ; Reason. */\n",
            "/* cppcheck-suppress-begin unusedFunction ; Reason. */\n"
            "/* cppcheck-suppress-end unusedFunction */\nvoid f(void);\n",
            "/* cppcheck-suppress unusedFunction ; Reason. */ int f(void);\n",
        ]
        for source in examples:
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.parse(source)

    def test_analysis_integrity_diagnostics_cannot_be_suppressed(self):
        for rule in PROTECTED_IDS:
            for suffix in ("", "-file", "-macro", "-begin"):
                with self.subTest(rule=rule, suffix=suffix), self.assertRaisesRegex(
                        ValueError, "analysis integrity"):
                    self.parse(f"/* Reason. */\n/* cppcheck-suppress{suffix} {rule} ; Reason. */\n"
                               "#define NEXT 1\n")

    def test_inline_exception_requires_a_valid_catalogue(self):
        catalogue = '<results><errors><error id="constParameterPointer"/></errors></results>'
        entries = self.parse(
            "/* cppcheck-suppress constParameterPointer ; Kernel header. */\nint value;\n")
        validate_ids(entries, catalogue)
        with self.assertRaisesRegex(ValueError, "empty or incomplete"):
            validate_ids(entries, "<results><errors/></results>")
        with self.assertRaisesRegex(ValueError, "Unknown inline.*typoId"):
            validate_ids([dict(entries[0], rule="typoId")], catalogue)

    def test_blocks_require_the_same_symbol_at_both_ends(self):
        with self.assertRaisesRegex(ValueError, "unmatched suppression end"):
            self.parse("/* Reason. */\n"
                       "/* cppcheck-suppress-begin constParameterPointer symbolName=one ; Fixture. */\n"
                       "void f(char *one);\n"
                       "/* cppcheck-suppress-end constParameterPointer symbolName=two */\n")

    def test_adjacent_markers_share_one_contiguous_contract(self):
        contract = "/*\n * Kept for\n * external callers.\n */\n"
        group = ("/* cppcheck-suppress unusedFunction */\n"
                 "/* cppcheck-suppress constParameterPointer */\nvoid f(char *p);\n")
        entries = self.parse(contract + group)
        self.assertEqual([row["reason"] for row in entries], ["Kept for external callers."] * 2)
        for separator in ("\n", "int data;\n", "// another comment\n"):
            with self.assertRaises(ValueError):
                self.parse(contract + separator + group)


if __name__ == "__main__":
    unittest.main()
