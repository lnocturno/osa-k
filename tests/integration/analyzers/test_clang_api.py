"""Verify what clang-tidy recognizes after converting project API lists."""

import json
import shutil
import unittest
from collections import Counter
from compression import zstd

from tests.fixtures.managed import ManagedProject


@unittest.skipUnless(shutil.which("clang-tidy"), "clang-tidy absent")
class ClangApiTest(ManagedProject):
    def test_project_functions_extend_native_checks(self):
        path = self.root / "settings/clang-tidy/config.json"
        config = json.loads(path.read_bytes())
        config.update(checks=["bugprone-suspicious-string-compare", "bugprone-unused-return-value"],
                      string_compare_functions=["sample_compare", "other_compare"],
                      checked_functions=["^::sample_(get|open)$", "^::other_get$"])
        path.write_text(json.dumps(config))
        source = self.root / "src/unit.c"
        source.write_text("""
int sample_compare(const char *, const char *);
int other_compare(const char *, const char *);
int sample_get(void);
int sample_open(void);
int other_get(void);
int unrelated(void);
int strcmp(const char *, const char *);
int f(const char *a, const char *b)
{
    sample_get();
    sample_open();
    other_get();
    unrelated();
    strcmp(a, b);
    return (sample_compare(a, b) == 42) + (other_compare(a, b) == 42);
}
""")
        run = self.logs / "test"
        self.invoke("clang-tidy", "--compile-commands", self.database, "--run-dir", run, status=1)
        ledger = run / "reports/clang-tidy/findings.json.zst"
        records = json.loads(zstd.decompress(ledger.read_bytes()))["findings"]
        self.assertEqual(Counter(item["rule"] for item in records
                                 if item["rule"].startswith("bugprone-")), {
            "bugprone-suspicious-string-compare": 2, "bugprone-unused-return-value": 4,
        })
