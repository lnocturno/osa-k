"""Exercise coccicheck native in an isolated checkout."""

import unittest

from .fixture import COCCI, SPATCH, CoccicheckCase


class CoccicheckNativeTest(CoccicheckCase):
    @unittest.skipUnless(SPATCH, "spatch is not installed")
    def test_real_spatch_selected_consumer_uses_and_validates_header_exceptions(self):
        self.rule.unlink()
        self.rule = self.rules / "fixture.cocci"
        self.rule.write_text("""// Options: --all-includes --include-headers
virtual report
@r@
position p;
@@
use@p(...)
@script:python depends on report@
p << r.p;
@@
coccilib.report.print_report(p[0], "header finding")
""")
        header = self.source.with_name("fixture.h")
        self.source.write_text('#include "fixture.h"\nvoid f(void) { hdr(); }\n')
        for marker, status, expected in (
                ("", 1, "1 active findings"),
                ("/* coccinelle-suppress fixture ; Fixture primitive. */\n", 0,
                 "1/1 eligible declarations matched"),
                ("/* coccinelle-suppress fixture */\n", 2, "requires a reason"),
                ("/* coccinelle-suppress absent ; Fixture primitive. */\n", 2,
                 "unknown Coccinelle rule")):
            with self.subTest(marker=marker):
                header.write_text(marker + "static inline void hdr(void) { use(0); }\n")
                self.git("add", "src")
                result = self.run_driver(COCCI, str(self.source),
                                          env=dict(self.env, spatch=SPATCH))
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                self.assertIn(expected, result.stdout + result.stderr)

    @unittest.skipUnless(SPATCH, "spatch is not installed")
    def test_real_spatch_excludes_included_vendor_headers_by_default(self):
        self.rule.write_text("""// Options: --all-includes --include-headers
virtual report
@r@
position p;
@@
use@p(...)
@script:python depends on report@
p << r.p;
@@
coccilib.report.print_report(p[0], "fixture finding")
""")
        vendor = self.root / "src/vendor"
        vendor.mkdir()
        (vendor / "vendor.h").write_text("static inline void vendor(void) { use(0); }\n")
        self.source.write_text('#include "../vendor/vendor.h"\nvoid f(void) { use(1); }\n')
        for include in ("0", "1"):
            with self.subTest(include=include):
                result = self.run_driver(
                    COCCI, str(self.source),
                    env=dict(self.env, spatch=SPATCH, INCLUDE_VENDOR=include),
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("sample.c:", result.stdout)
                self.assertEqual(any("vendor.h:" in line and line.endswith("fixture finding")
                                     for line in result.stdout.splitlines()),
                                 include == "1", result.stdout)

    @unittest.skipUnless(SPATCH, "spatch is not installed")
    def test_real_spatch_reports_in_full_and_selected_runs(self):
        self.rule.write_text("""// Options: --no-includes --include-headers
virtual report
@r@
position p;
@@
use@p(...)
@script:python depends on report@
p << r.p;
@@
coccilib.report.print_report(p[0], "fixture finding")
""")
        source = self.source.with_name("sample [a].c")
        self.source.rename(source)
        source.write_text("void f(void *p) { use(p); }\n")
        self.init_repository()
        userspace = []
        for name in ("userspace/reader/main.c", "userspace/writer/writer.c",
                     "userspace/include/shared.h"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("static inline void fixture(void *p) { use(p); }\n")
            userspace.append(path)
        self.git("add", "userspace")
        source.write_text(source.read_text() + "/* Changed source. */\n")
        env = dict(self.env, spatch=SPATCH)
        for script, args, expected in (
            (COCCI, (), [source, *userspace]),
            (COCCI, (str(source),), [source]),
            (COCCI, (str(userspace[0]),), [userspace[0]]),
        ):
            with self.subTest(script=script, args=args):
                result = self.run_driver(script, *args, env=env)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("fixture finding", result.stdout)
                for path in expected:
                    self.assertIn(path.name + ":", result.stdout)
