"""Keep parser limitations distinct from diagnostic counts and exception usage."""

import unittest

from osa_k.analyzers.coccicheck.limits import compare_limits, validate_limits, validate_skipped
from osa_k.analyzers.coccicheck.settings import configure


class LimitsTest(unittest.TestCase):
    def setUp(self):
        self.row = dict(file="src/a.h", name="MACRO", line=10, message="parse error",
                        definition_sha256="a" * 64, occurrences=3, rules={"a": 2, "b": 1}, reason="Model")

    def test_models_are_optional_individually(self):
        for names in ([], ["macros"], ["iterators"], ["macros", "iterators"]):
            files = [dict(name=n, path=n) for n in names]
            self.assertEqual(configure("config", {}, files)["files"], {n: n for n in names})
        for names in (["typo"], ["macros", "macros"]):
            with self.assertRaises(ValueError):
                configure("config", {}, [dict(name=n, path=n) for n in names])

    def test_line_shifts_repeated_definitions_and_rule_changes(self):
        moved = dict(self.row, line=50)
        self.assertEqual(compare_limits([self.row], [moved]), dict(added=[], removed=[], changed=[]))
        changed = dict(moved, rules={"a": 1, "b": 2})
        added = dict(moved, definition_sha256="b" * 64)
        extra = dict(self.row, line=40)
        delta = compare_limits([self.row, extra], [changed, added])
        self.assertEqual(delta, dict(added=[added], removed=[extra], changed=[dict(before=self.row, after=changed)]))

    def test_skipped_rule_evidence_must_match_count_policy_and_digests(self):
        rules = dict(skip_non_report_rules=True)
        skipped = [dict(rule="api/patch.cocci", reason="no_report_mode")]
        hashes = {"skipped_rule/api/patch.cocci": "a" * 64}
        validate_skipped(skipped, rules, hashes, 1)
        for args in ((skipped, rules, hashes, 0), (skipped, rules, {}, 1),
                     (skipped, dict(skip_non_report_rules=False), hashes, 1),
                     (skipped * 2, rules, hashes, 2)):
            with self.assertRaises(ValueError):
                validate_skipped(*args)

    def test_inconsistent_rule_counts_and_unknown_notices_are_rejected(self):
        def check(rows, warnings):
            sources = dict(input_sha256={"rule/a": "a" * 64, "rule/b": "b" * 64},
                           selected=["src/a.c"], completed=["src/a.c"],
                           coccinelle=dict(coverage_limits=rows, tool_warnings=warnings, skipped_rules=[]))
            policy = dict(source_roots=["src"], source_suffixes=[".h", ".c"],
                          exclude_files=[dict(glob="src/private.h", reason="Internal")],
                          macro_definition_errors=dict(enabled=True, reason="Model"))
            validate_limits(sources, dict(completed=2, excluded=0),
                            dict(configured_policy=policy, effective_excluded_directories=["src/vendor"]))

        check([self.row], [])
        check([dict(self.row, file="src/a.c")], [])
        for file in ("src/b.c", "src/vendor/a.h", "src/private.h", "elsewhere/a.h",
                     "/src/a.h", "src/../src/a.h", "src/./a.h"):
            with self.subTest(file=file), self.assertRaises(ValueError):
                check([dict(self.row, file=file)], [])
        for rows in ([self.row, self.row], [dict(self.row, rules={"unknown": 3})],
                     [dict(self.row, occurrences=4)], [dict(self.row, line=0)]):
            with self.assertRaises(ValueError):
                check(rows, [])
        with self.assertRaises(ValueError):
            check([], [dict(rule="a", reason="Unexpected", message="Unknown", occurrences=1)])
