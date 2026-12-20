"""An exact exception must become inactive when its source becomes ambiguous."""

from pathlib import Path
import tempfile
import unittest

from osa_k.analyzers.clang_common.policy import anchored
from osa_k.analyzers.clang_tidy.diagnostics import location


class AnchorTests(unittest.TestCase):
    def test_anchor_uses_the_lf_coordinates_of_the_clang_offset(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "api.c"
        code = b"/* part\f two */\r\nreviewed();\r\nother();\r\n"
        path.write_bytes(code)
        item = dict(file="api.c", rule="rule", message="problem", source=["reviewed();"])
        for call, expected in ((b"reviewed", True), (b"other", False)):
            site = location(dict(FilePath="api.c", FileOffset=code.index(call), Message="problem"), root)
            self.assertEqual(anchored(item, dict(site, checker="rule"), [root]), expected)

    def test_only_one_explanation_for_the_diagnostic_site(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "api.h"
        code = "void f(void) {\n    call();\n}\n"
        path.write_text(code)
        item = dict(file="api.h", rule="rule", message="problem", source=["void f(void) {", "call();"])
        row = dict(file=str(path), checker="rule", message="problem", line=2)
        self.assertTrue(anchored(item, row, [root]))
        self.assertFalse(anchored(item, row, [root.parent]))
        for changes in (dict(line=1), dict(message="other"), dict(checker="other")):
            self.assertFalse(anchored(item, row | changes, [root]))
        path.write_text(code * 2)
        self.assertFalse(anchored(item, row, [root]))
