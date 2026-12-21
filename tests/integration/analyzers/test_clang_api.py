"""Exercise project policies against native clang-tidy diagnostics."""

import json
import shutil
import unittest
from collections import Counter
from compression import zstd

from tests.fixtures.managed import ManagedProject


@unittest.skipUnless(shutil.which("clang-tidy"), "clang-tidy absent")
class ClangApiTest(ManagedProject):
    def test_only_the_reviewed_macro_assignment_is_exempt(self):
        path = self.root / "settings/clang-tidy/config.json"
        config = json.loads(path.read_bytes())
        check = "bugprone-assignment-in-if-condition"
        exception = dict(id=check, origin="project", file="src/read.h", macro="READ",
                         message="an assignment within an 'if' condition is bug-prone",
                         reason="The expression stores its input in a temporary.")
        config.update(checks=[check], macro_exceptions=[exception])
        path.write_text(json.dumps(config))
        (self.root / "src/read.h").write_text("""
#define READ(x) ({ int tmp; tmp = (x); tmp; })
#define WRAP(x) READ(x)
#define STORE(x, y) ((x) = (y))
""")
        (self.root / "src/unit.c").write_text("""#include "read.h"
int f(int a, int b) {
    if (WRAP(a)) return 1;
    if (WRAP((a = b))) return 2;
    if (WRAP(STORE(a, b))) return 3;
    if ((a = b)) return 4;
    return 0;
}
""")
        run = self.logs / "test"
        self.invoke("clang-tidy", "--compile-commands", self.database, "--run-dir", run, "--audit", status=1)
        directory = run / "reports/clang-tidy"
        data = json.loads(zstd.decompress((directory / "findings.json.zst").read_bytes()))
        rows = [r for r in data["findings"] if r["rule"] == check]
        self.assertCountEqual([r["line"] for r in rows if not r["suppressed"]], [4, 5, 6])
        self.assertCountEqual([r["line"] for r in rows if r["matches"] == ["macro_exceptions/0"]], [3, 4, 5])
        self.assertEqual(json.loads((directory / "sources.json").read_bytes())["completed"], ["src/unit.c"])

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
