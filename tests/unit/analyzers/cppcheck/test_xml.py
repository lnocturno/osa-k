"""Preserve multi-location XML findings and fail closed on partial evidence."""

import unittest
from osa_k.analyzers.cppcheck.diagnostics import checker_summary, diagnostics, read_xml
from tests.fixtures.project import project


class XmlTest(unittest.TestCase):
    def test_dependency_exclusions_require_every_location(self):
        ctx = project()
        for other, count in (("src/vendor/aux.h", 1), ("src/core/file.c", 0)):
            rows = read_xml(f'<results version="2"><cppcheck version="2.22"/><errors>'
                            '<error id="example" msg="text &amp; more" severity="warning">'
                            '<location file="src/vendor/base.h" line="4"/>'
                            f'<location file="{other}" line="7" info="caller"/>'
                            '</error></errors></results>')
            self.assertEqual(diagnostics(ctx, rows)[3]["warning", "example"], count)

    def test_checker_summary_cannot_mask_an_empty_or_contradictory_inventory(self):
        for message in ("Active checkers: 0/2", "Active checkers: 3/2", "unknown summary"):
            rows = read_xml('<results version="2"><cppcheck version="2.22"/><errors>'
                            f'<error id="checkersReport" severity="information" msg="{message}"/>'
                            '</errors></results>')
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, "checker summary"):
                checker_summary(rows)

    def test_missing_fields_or_truncated_xml_never_count_as_clean(self):
        for data in ("<results>", '<results version="2"><errors/></results>',
                     '<results version="2"><cppcheck version="2"/><errors/><errors/></results>',
                     '<results version="2"><cppcheck version="2"/><cppcheck version="2"/><errors/></results>',
                     '<results version="2"><cppcheck version="2"/><errors><error/></errors></results>'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                read_xml(data)
