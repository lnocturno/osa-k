"""Check native rule compatibility changes against positive and negative fixtures."""

import hashlib
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from osa_k.analyzers.coccicheck.rules import instrument_rule

from tests.requirements import SPATCH, STREAM_OPEN


class RuleTests(unittest.TestCase):
    def test_namespace_rewrite_requires_the_exact_rule_content_and_name(self):
        from osa_k.analyzers.coccicheck import compat

        name = Path("add_namespace.cocci")
        script = "// Dummy rule for report mode\n@script:python depends on report@\n@@\npass\n"
        raw = ("@has_ns_import@\n@@\nsomething\n" + script).encode()
        with patch.object(compat, "NAMESPACE_SHA256", hashlib.sha256(raw).hexdigest()):
            text, details = compat.adapt(name, raw)
            self.assertEqual(text, script)
            self.assertTrue(details["changes"])
            for other, source in ((name, raw + b"\n"), (Path("other.cocci"), raw)):
                text, details = compat.adapt(other, source)
                self.assertEqual(text, source.decode())
                self.assertFalse(details["changes"])

    def test_nonempty_seek_pattern_is_preserved(self):
        text = ("@ has_no_llseek @\nidentifier fops0.fops;\n@@\n"
                "  struct file_operations fops = {\n    .llseek = no_llseek,\n  };\n\n"
                "@ maybe_stream depends on !has_llseek || has_no_llseek @\n@@\n")
        with tempfile.TemporaryDirectory(prefix="osa-k-cocci-rule-") as temporary:
            root = Path(temporary)
            source = root / "stream_open.cocci"
            source.write_text(text)
            adapted = root / "adapted.cocci"
            instrument_rule(source, adapted)
            self.assertIn(text, adapted.read_text())
            self.assertEqual(source.read_text(), text)

    @unittest.skipUnless(SPATCH and STREAM_OPEN.is_file(), "native stream_open rule is unavailable")
    def test_stream_open_symbols_preserve_positive_and_negative_matches(self):
        original = STREAM_OPEN.read_bytes()
        with tempfile.TemporaryDirectory(prefix="osa-k-cocci-rule-") as temporary:
            root = Path(temporary)
            adapted = root / "adapted.cocci"
            instrument_rule(STREAM_OPEN, adapted)
            for methods in (("read",), ("write",), ("read", "write")):
                for opener, seek in (("nonseekable_open", "noop_llseek"),
                                     ("nonseekable_open", None),
                                     ("other_open", "noop_llseek"),
                                     ("nonseekable_open", "other_llseek")):
                    with self.subTest(methods=methods, opener=opener, seek=seek):
                        source = root / "fixture.c"
                        source.write_text(
                            "int open_stream(struct inode *i, struct file *f) {\n"
                            f"return {opener}(i, f);\n}}\n"
                            "ssize_t reader(struct file *f, char *buf, size_t len, loff_t *pos) {\n"
                            "return consume(buf, len);\n}\n"
                            "ssize_t writer(struct file *f, const char *buf, size_t len, "
                            "loff_t *pos) { return produce(buf, len); }\n"
                            "static struct file_operations ops = { .open = open_stream,\n"
                            + (".read = reader,\n" if "read" in methods else "")
                            + (".write = writer,\n" if "write" in methods else "")
                            + (f".llseek = {seek},\n" if seek else "") + "};\n")
                        outputs = []
                        for rule in (STREAM_OPEN, adapted):
                            result = subprocess.run(
                                [SPATCH, "--sp-file", str(rule), "-D", "report", "--no-includes",
                                 "--no-show-diff", "--parse-error-msg", str(source)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=30,
                            )
                            self.assertEqual(result.returncode, 0, result.stdout)
                            self.assertNotRegex(result.stdout, r"(?m)^(?:parse|semantic) error")
                            outputs.append(result.stdout)
                        pattern = r"(?m)^.+:\d+:\d+(?:-\d+)?: (?:WARNING|ERROR): .+$"
                        before, after = (re.findall(pattern, output) for output in outputs)
                        # Old kernel rules have an empty has_no_llseek pattern,
                        # so a custom seek handler incorrectly qualifies there.
                        if seek != "other_llseek":
                            self.assertEqual(after, before)
                        expected = int(opener == "nonseekable_open" and seek != "other_llseek")
                        self.assertEqual(len(after), expected, outputs[1])
                        self.assertNotIn("should noop_llseek be a metavariable", outputs[1])
                        self.assertNotIn("should nonseekable_open be a metavariable", outputs[1])
                        self.assertNotRegex(outputs[1], r"(?mi)^warning:")
        self.assertEqual(STREAM_OPEN.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
