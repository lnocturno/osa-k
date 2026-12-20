"""Keep rule-specific suppression scope independent of native frontend coverage."""

import unittest

from osa_k.analyzers.coccicheck.exceptions import matching_exceptions, source_exceptions
from osa_k.analyzers.coccicheck.compat import DO_DIV_SHA256, DO_DIV_WARNING, tool_warning


class ExceptionTests(unittest.TestCase):
    def test_line_and_macro_do_not_suppress_neighboring_findings(self):
        source = ('/* coccinelle-suppress choice ; Keep user formatting. */\n'
                  'emit(flag ? "yes" : "no");\n'
                  '/* coccinelle-suppress-macro minmax ; Implements the primitive. */\n'
                  '#define MIN(x, y) \\\n ((x) < (y) ? (x) : (y))\n'
                  'other();\n')
        entries = source_exceptions(source, "file.c")
        self.assertTrue(matching_exceptions(entries, "choice", "file.c", 2))
        self.assertTrue(matching_exceptions(entries, "minmax", "file.c", 5))
        for args in (("choice", "file.c", 3), ("minmax", "file.c", 6),
                     ("other", "file.c", 2), ("choice", "other.c", 2)):
            self.assertFalse(matching_exceptions(entries, *args))

    def test_file_and_explicit_block_scopes_are_bounded(self):
        source = ('/* coccinelle-suppress-file choice ; Reviewed file contract. */\n'
                  'first();\n'
                  '/* coccinelle-suppress-begin minmax ; Primitive implementation. */\n'
                  'second();\nthird();\n'
                  '/* coccinelle-suppress-end minmax */\nlast();\n')
        entries = source_exceptions(source, "file.c")
        self.assertTrue(matching_exceptions(entries, "choice", "file.c", 7))
        self.assertTrue(matching_exceptions(entries, "minmax", "file.c", 4))
        self.assertFalse(matching_exceptions(entries, "minmax", "file.c", 7))

    def test_strings_are_not_declarations_and_invalid_markers_fail(self):
        source = 'const char *s = "/* coccinelle-suppress rule ; reason */";\n'
        self.assertEqual(source_exceptions(source, "file.c"), [])
        for text in (
                '/* coccinelle-suppress rule */\nx();\n',
                '/* coccinelle-suppress rule ; */\nx();\n',
                '/* coccinelle-suppress-macro rule ; reason */\nx();\n',
                'x(); /* coccinelle-suppress rule ; reason */\n',
                'x();\n/* coccinelle-suppress-file rule ; reason */\n',
                '/* coccinelle-suppress-begin rule ; reason */\nx();\n',
                '/* coccinelle-suppress-end rule */\n',
                '//coccinelle:skip_start\nx();\n//coccinelle:skip_end\n'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                source_exceptions(text, "file.c")

    def test_tool_warning_is_bound_to_exact_rule_and_message(self):
        self.assertIsNotNone(tool_warning("do_div", DO_DIV_WARNING, DO_DIV_SHA256))
        self.assertIsNone(tool_warning("other", DO_DIV_WARNING, DO_DIV_SHA256))
        self.assertIsNone(tool_warning("do_div", DO_DIV_WARNING + "!", DO_DIV_SHA256))
        self.assertIsNone(tool_warning("do_div", DO_DIV_WARNING, "0" * 64))


if __name__ == "__main__":
    unittest.main()
