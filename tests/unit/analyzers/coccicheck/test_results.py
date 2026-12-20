"""Keep native failures blocking and macro coverage limits visible in results."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.fixtures.project import (
    load,
    project,
)

from osa_k.runtime.files import write_record
from osa_k.analyzers.coccicheck.results import collect, summary
from osa_k.analyzers.coccicheck.rules import COMPLETE, STARTED
from osa_k.analyzers.coccicheck.coverage import coverage
from osa_k.analyzers.coccicheck.workers import input_groups


class ResultTests(unittest.TestCase):
    def test_input_groups_bound_parser_history_and_preserve_every_path(self):
        for size in (0, 1, 3, 32, 65, 639):
            names = [f"src/file {i}.c" for i in range(size)]
            with self.subTest(size=size), tempfile.TemporaryDirectory() as directory:
                groups = input_groups(Path(directory), names)
                inputs = [[line for line in path.read_text().splitlines() if line] for path in groups]
                self.assertTrue(all(0 < len(group) <= 32 for group in inputs))
                self.assertCountEqual([item for group in inputs for item in group], names)

    def test_iterator_sources_never_follow_consumers(self):
        names = ["first.c", "first.h", "other.c", "second.h", "third.h"]
        definitions = {"first.h", "second.h", "third.h"}
        with tempfile.TemporaryDirectory() as directory:
            groups = input_groups(Path(directory), names, definitions)
            inputs = [p.read_text().split() for p in groups]
            self.assertTrue(definitions <= {group[0] for group in inputs})
            self.assertCountEqual([item for group in inputs for item in group], names)

    def test_compact_summary_shows_active_locations_before_coverage_and_exceptions(self):
        result = dict(findings=[
            dict(file="src/unit.c", line=10, column="2-8", rule="minmax",
                 message="opportunity for max()", exception=None),
            dict(file="src/unit.c", line=20, rule="minmax", message="approved finding",
                 matches=[dict(file="src/unit.c", comment_line=19)],
                 exception=dict(file="src/unit.c", comment_line=19, reason="Primitive.")),
        ], tool_warnings=[], incomplete=[dict(rule="minmax", message="worker incomplete")],
            coverage_limits=[])
        text = summary(project(), result, ["src/unit.c"], [], [], [], 2)
        self.assertIn("src/unit.c:10:2-8: [minmax] opportunity for max()", text)
        self.assertIn("INCOMPLETE [minmax]: worker incomplete", text)
        self.assertIn("Excepted findings: 1", text)
        self.assertNotIn("approved finding", text)
        order = [text.index(label) for label in ("Active diagnostics", "Analysis failures",
                                                "Coverage and completion", "Environment messages",
                                                "Excepted findings")]
        self.assertEqual(order, sorted(order))

    def test_source_failure_or_missing_completion_remains_fatal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            group = root / "inputs.txt"
            group.write_text("source.c\n")
            output = root / "worker.log"
            for text, status in ((f"{STARTED}\nHANDLING: source.c\nparse error\n{COMPLETE}\n", 0),
                                 (f"{STARTED}\nHANDLING: source.c\n", 0),
                                 (f"{STARTED}\n{COMPLETE}\n", 0),
                                 (f"{STARTED}\nHANDLING: source.c\n{COMPLETE}\n", 7)):
                output.write_text(text)
                result = coverage(project(root, "coccicheck"), output, group, status, "rule")
                self.assertFalse(result["complete"])
                self.assertTrue(result["failures"] or result["native_status"])

    def test_handled_paths_take_precedence_over_failure_keywords(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            group = root / "inputs.txt"
            output = root / "worker.log"
            ctx = project(root, "coccicheck")
            for name in ("error.c", "warning.h", "timeout/work.c", "error:12:work.c"):
                with self.subTest(name=name):
                    group.write_text(name + "\n")
                    report = f"{name}:3:4: real finding"
                    output.write_text(f"{STARTED}\nHANDLING: {name}\n{report}\n{COMPLETE}\n")
                    worker = coverage(ctx, output, group, 0, "rule")
                    self.assertTrue(worker["complete"], worker["failures"])
                    self.assertEqual(worker["reports"], [(report, name, "3", "4", "real finding")])

            failure = "error: see timeout/work.c:3:4: parse error"
            group.write_text("timeout/work.c\n")
            output.write_text(f"{STARTED}\nHANDLING: timeout/work.c\n{failure}\n{COMPLETE}\n")
            worker = coverage(ctx, output, group, 0, "rule")
            self.assertFalse(worker["complete"])
            self.assertEqual(worker["failures"], [failure])
            self.assertFalse(worker["reports"])

    def test_unexpected_tool_notices_and_frontend_errors_block_completion(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            group = root / "inputs.txt"
            group.write_text("source.c\n")
            output = root / "worker.log"
            output.write_text(f"{STARTED}\nHANDLING: source.c\nparse error\n<string>:1: Warning: unknown\n{COMPLETE}\n")
            ctx = project(root, "coccicheck")
            failures = coverage(ctx, output, group, 0, "rule")["failures"]
            self.assertIn("parse error", failures)
            self.assertIn("<string>:1: Warning: unknown", failures)

    def test_policy_limits_are_visible_but_do_not_override_native_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "src").mkdir()
            (root / "src/source.h").write_text('#define STAMP "12:34:56"\n#define PRIVATE static\n')
            group = root / "inputs.txt"
            group.write_text("src/source.h\n")
            output = root / "worker-000.log"
            raw_error = ("semantic error storage class specified for macro type decl\n"
                         " = error in src/source.h; set verbose_parsing for more info\n"
                         'badcount: 1\nbad: #define STAMP "12:34:56"\n'
                         "BAD:!!!!! #define PRIVATE static\n")
            runs = [dict(rule="rule", directory=str(root), groups=1, status=0, adaptation={"changes": []})]
            for enabled, status, adjacent in ((True, 0, False), (True, 7, False), (False, 0, False),
                                              (True, 0, True), (False, 0, True)):
                with self.subTest(enabled=enabled, status=status, adjacent=adjacent):
                    report = "src/other.h:3:4: real finding\n" if adjacent else ""
                    log = f"{STARTED}\nHANDLING: src/source.h\n{raw_error}{report}{COMPLETE}\n"
                    output.write_text(log)
                    policy = dict(load("coccicheck"), macro_definition_errors={
                        "enabled": enabled, "reason": "Native macro limitation."})
                    ctx = project(root, "coccicheck", policy)
                    worker = coverage(ctx, output, group, status, "rule")
                    self.assertEqual(output.read_text(), log)
                    write_record(root / "groups.json.zst", [worker])
                    self.assertEqual(worker["complete"], enabled and status == 0)
                    self.assertEqual(len(worker["coverage_limits"]), int(enabled))
                    result = collect(project(root, "coccicheck"), runs, [])
                    hits = [(row["file"], row["line"], row["message"]) for row in result["findings"]]
                    self.assertEqual(hits, [("src/other.h", 3, "real finding")] if adjacent else [])
                    if enabled and status == 0 and not adjacent:
                        text = summary(project(), result, ["src/source.h"], runs, [], [], 0)
                        self.assertEqual(text.splitlines()[0],
                                         "Coccinelle: PASS; 0 active findings")
                        self.assertIn("1 occurrences; 1 definitions", text)
                        self.assertIn("src/source.h:2: semantic error", text)
                        self.assertIn("[PRIVATE]", text)
                        self.assertIn("_Generic", text)
                        self.assertEqual(worker["coverage_limits"][0]["excerpt"],
                                         raw_error.splitlines())

    def test_generated_hint_and_excluded_source_errors_remain_fatal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            group = root / "inputs.txt"
            group.write_text("src/source.c\n")
            output = root / "worker-000.log"
            for name in ("build/.cache/builtins.h", "scripts/coccicheck/macros.h",
                         "src/vendor/include/fixture.h"):
                with self.subTest(file=name):
                    source = root / name
                    source.parent.mkdir(parents=True, exist_ok=True)
                    source.write_text("#define PRIVATE static\n")
                    output.write_text(f"{STARTED}\nHANDLING: src/source.c\nparse error\n"
                                      f" = error in {name}; set verbose_parsing for more info\n"
                                      "badcount: 1\nBAD:!!!!! #define PRIVATE static\n"
                                      f"{COMPLETE}\n")
                    with mock.patch.dict("os.environ", INCLUDE_VENDOR="0"):
                        worker = coverage(project(root, "coccicheck"), output, group, 0, "rule")
                    failures = worker["failures"]
                    self.assertIn("parse error", failures)
                    self.assertFalse(worker["coverage_limits"])
                    self.assertFalse(worker["complete"])

    def test_findings_keep_native_locations_and_only_match_their_rule(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "worker-000.log"
            source = root / "src/header.h"
            group = root / "inputs.txt"
            group.write_text("src/header.h\n")
            native = f"{source}:5:0-4: opportunity for min()"
            output.write_text(f"{STARTED}\nHANDLING: src/header.h\n{native}\n{COMPLETE}\n")
            worker = coverage(project(root, "coccicheck"), output, group, 0, "minmax")
            write_record(root / "groups.json.zst", [worker])
            entries = [dict(file="src/header.h", line=5, end_line=6, comment_line=4,
                            rule="minmax", reason="Primitive.")]
            runs = [dict(directory=str(root), groups=1, rule="minmax", status=0,
                         adaptation={"changes": []})]
            result = collect(project(root, "coccicheck"), runs, entries)
            finding = result["findings"][0]
            self.assertEqual(finding["file"], "src/header.h")
            self.assertEqual(finding["line"], 5)
            self.assertEqual(finding["column"], "0-4")
            self.assertEqual(finding["native"], native)
            self.assertIsNotNone(finding["exception"])
            text = summary(project(), result, ["src/header.h"], runs, [], entries, 0)
            self.assertIn("0 active findings", text)
            self.assertIn("Excepted findings: 1", text)
            self.assertIn("1/1 eligible declarations matched", text)
            through_consumer = summary(project(), result, ["src/consumer.c"], runs,
                                       [], entries, 0)
            self.assertIn("1/1 eligible declarations matched", through_consumer)
            runs[0]["rule"] = "different"
            self.assertIsNone(collect(project(root, "coccicheck"), runs, entries)["findings"][0]["exception"])


if __name__ == "__main__":
    unittest.main()
