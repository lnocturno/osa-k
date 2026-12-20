"""Source annotations and compiler locations must count the same physical lines."""

from functools import partial
import unittest

from osa_k.analyzers.clang_tidy import exceptions as tidy
from osa_k.analyzers.coccicheck import exceptions as cocci
from osa_k.analyzers.cppcheck import exceptions as cppcheck
from osa_k.analyzers.csa import exceptions as csa


class SourceLinesTest(unittest.TestCase):
    def test_c_whitespace_does_not_shift_exceptions_to_the_next_statement(self):
        parsers = {
            "coccinelle-suppress rule": cocci.source_exceptions,
            "cppcheck-suppress variableScope": cppcheck.source_exceptions,
            "csa-suppress core.NullDereference": csa.source_exceptions,
            "NOLINTNEXTLINE(bugprone-sizeof-expression)": partial(
                tidy.source_exceptions, checks=["bugprone-sizeof-expression"]),
        }
        for marker, parse in parsers.items():
            for space in ("\f", "\v"):
                with self.subTest(marker=marker, space=space):
                    source = f"int x;{space}\n/* {marker} ; Reason */\n{space}int first;\nint second;\n"
                    entry, = parse(source, "a.c")
                    self.assertEqual((entry["comment_line"], entry["line"], entry["end_line"]), (2, 3, 3))
                    if marker.startswith("coccinelle"):
                        self.assertFalse(cocci.matching_exceptions([entry], "rule", "a.c", 4))

    def test_terminal_newline_does_not_create_a_target_for_nextline(self):
        source = "// NOLINTNEXTLINE(check-name) ; Reason\n"
        with self.assertRaisesRegex(ValueError, "no source after"):
            tidy.source_exceptions(source, "a.c", ["check-name"])
