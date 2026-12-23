"""Review only complete constructs and exact native diagnostic identities."""

from pathlib import Path
import unittest

from osa_k.analyzers.checkpatch.exceptions import declare_layouts, index_exceptions, record
from osa_k.analyzers.checkpatch.native import Input
from osa_k.analyzers.checkpatch.sources import source_exceptions
from osa_k.reporting.findings import Findings

POLICY = {
    "max_line_length": 12,
    "version_comparisons": [{"codes": [{"name": "V", "constructor": "MAKE", "arity": 2}],
                             "integers": ["LEVEL"], "reason": "Vendor guards."}],
    "logging_calls": [{"file_glob": "src/*.c", "names": ["log"], "reason": "Keep formats whole."}],
}


def review(source, rule, number=1, *, message="test", extra=None, quoted=None):
    line = source.splitlines()[number - 1] if quoted is None else quoted
    event = dict(severity="WARNING", type=rule, message=f"{message}\n#1: FILE: src/a.c:{number}:\n+{line}\n")
    ledger = Findings("checkpatch")
    declare_layouts(ledger, POLICY)
    sources = {"src/a.c": source, **(extra or {})}
    index = index_exceptions(sources, POLICY, ledger, None)
    record([Input("-", [event], 1)], Path("/tmp"), sources, POLICY, ledger, None, index)
    return ledger.rows[0]["matches"]


class LayoutTest(unittest.TestCase):
    def test_complete_versions(self):
        rule = "CONSTANT_COMPARISON"
        source = "#if defined(F) && (V >= MAKE(1,2) || \\\n LEVEL - 0 == 1)"
        self.assertEqual(review(source, rule, 2), ["version_comparisons/0"])
        for bad in ("#if defined(F)", "#if V >= MAKE(1)", "#if LEVEL < 2 || unsafe",
                    "#if LEVEL < 2 && \\\n\0", "/*\n#if LEVEL < 1\n*/", "#if (LEVEL < 2"):
            with self.subTest(bad=bad):
                self.assertFalse(review(bad, rule, 2 if bad.startswith("/*") else 1))
        self.assertFalse(review(source, rule, quoted="unrelated"))

    def test_format_must_end_the_line(self):
        sample = 'log("one " "two");'
        rule = "LONG_LINE_STRING"
        self.assertEqual(review(sample, rule), ["logging_calls/0"])
        self.assertFalse(review(sample + " other();", rule))
        self.assertFalse(review("/*\n" + sample + "\n*/", rule, 2))
        self.assertFalse(review("other_" + sample, rule))

    def test_two_symbol_declarations_can_share_one_rationale(self):
        reason = "Keep the ABI names."
        markers = ("/* checkpatch-suppress-symbol CAMELCASE symbolName=firstField */\n"
                   "/* checkpatch-suppress-symbol CAMELCASE symbolName=lastField */\n")
        for block in (f"/* {reason} */", f"/*\n * {reason}\n */"):
            entries = source_exceptions(block + "\n" + markers + "int firstField, lastField;", "api.h")
            self.assertEqual([(row["symbol"], row["reason"]) for row in entries],
                             [("firstField", reason), ("lastField", reason)])

    def test_symbol_may_be_reported_at_a_different_use(self):
        marker = "/* checkpatch-suppress-symbol CAMELCASE symbolName=theAPI ;\n * ABI name. */\n"
        extra = {"api.h": marker + "void theAPI(void);"}
        for name, result in (("theAPI", ["source/current/api.h:1"]), ("otherAPI", [])):
            self.assertEqual(review("theAPI(otherAPI);", "CAMELCASE", extra=extra,
                                    message=f"Avoid CamelCase: <{name}>"), result)
        with self.assertRaises(ValueError):
            source_exceptions(marker + 'char *msg = "theAPI";', "api.h")

    def test_annotated_comment_stops_before_the_next_statement(self):
        for rule in ("TYPO_SPELLING", "PREFER_FALLTHROUGH"):
            source = f"/* checkpatch-suppress {rule} ; Preserve wording. */\n/* text\n */\nbreak;"
            self.assertEqual(bool(review(source, rule, 1)), rule == "PREFER_FALLTHROUGH")
            self.assertTrue(review(source, rule, 2))
            self.assertTrue(review(source, rule, 3))
            self.assertFalse(review(source, rule, 4))
