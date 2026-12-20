"""Exercise coccicheck failures in an isolated checkout."""

from compression import zstd
import json
import unittest
from pathlib import Path

from .fixture import COCCI, SPATCH, CoccicheckCase


class CoccicheckFailuresTest(CoccicheckCase):
    def test_failed_rule_keeps_other_findings_and_does_not_stop_later_rules(self):
        self.init_repository()
        self.source.write_text(self.source.read_text() + "/* Changed. */\n")
        failing = self.rules / "a-failure.cocci"
        failing.write_text("virtual report\n@r@\n@@\nprobe(...);\n")
        spatch = self.bin / "spatch"
        body = spatch.read_text().replace(
            'if os.environ.get("FIXTURE_STATUS"):',
            'if "a-failure.cocci" in Path(args[args.index("--cocci-file") + 1]).name:\n'
            '    print("fixture failed rule", file=sys.stderr)\n'
            '    sys.exit(7)\n'
            'if os.environ.get("FIXTURE_STATUS"):',
        )
        spatch.write_text(body)
        for script, args in ((COCCI, ()),
                             (COCCI, (str(self.source),))):
            with self.subTest(script=script):
                self.calls.unlink(missing_ok=True)
                result = self.run_driver(script, *args)
                self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                self.assertEqual(len(self.invocations()), 2)
                self.assertIn("fixture finding", result.stdout)
                self.assertIn("fixture failed rule", (self.root / ".osa-k/cocci_kernel.log").read_text())

    def test_full_and_selected_preserve_reports_and_paths(self):
        self.init_repository()
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        for script, args in ((COCCI, ()),
                             (COCCI, ("src/core/sample.c",))):
            with self.subTest(script=script, args=args):
                result = self.run_driver(script, *args)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("fixture finding with literal \\n", result.stdout)
                call = self.invocations()[-1]
                self.assertTrue(Path(call[call.index("--cocci-file") + 1]).name.endswith(
                    self.rule.name))
                self.assertIn("--no-includes", call)
                self.assertNotIn("--jobs", call)
                self.assertNotIn("--max", call)

    def test_failures_reach_all_modes_with_raw_diagnostics(self):
        self.init_repository()
        self.source.with_name("other.c").write_text(self.source.read_text())
        self.git("add", "src")
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        for script, args in ((COCCI, ()),
                             (COCCI, ("src/core/sample.c",))):
            with self.subTest(script=script, args=args):
                env = dict(self.env, FIXTURE_STATUS="7")
                result = self.run_driver(script, *args, env=env)
                self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                self.assertIn("fixture analyzer failure", (self.root / ".osa-k/cocci_kernel.log").read_text())

    def test_frontend_failures_reject_native_success_in_all_modes(self):
        self.init_repository()
        self.source.write_text(self.source.read_text() + "/* Changed. */\n")
        for failure in ("parse error", "lexical error", "Fatal error: exception Not_found",
                        "warning: unrecognized frontend problem", "file timeout"):
            for script, args in ((COCCI, ()),
                                 (COCCI, (str(self.source),))):
                with self.subTest(failure=failure, script=script, args=args):
                    result = self.run_driver(
                        script, *args, env=dict(self.env, FIXTURE_FINDING=failure))
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("analysis is incomplete", result.stderr)
                    self.assertIn(failure, result.stdout)

    def test_incomplete_worker_records_cannot_report_a_clean_scan(self):
        original = (self.bin / "spatch").read_text()
        for record, replacement, reason in (
                ('print("OSA_K_COCCI_STARTED")', 'pass', "initialization"),
                ('print("OSA_K_COCCI_COMPLETE")', 'pass', "finalization"),
                ('print("HANDLING: " + name)', 'pass', "handling record"),
                ('print("HANDLING: " + name)', 'print("---HANDLING: " + name)',
                 "handling record")):
            with self.subTest(reason=reason, replacement=replacement):
                (self.bin / "spatch").write_text(original.replace(record, replacement))
                result = self.run_driver(
                    COCCI, self.source,
                    env=dict(self.env, FIXTURE_EMPTY="1"))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(reason, result.stderr)

    def test_implicit_native_options_cannot_hide_frontend_errors(self):
        spatch = self.bin / "spatch"
        spatch.write_text(spatch.read_text().replace(
            'shlex.join([sys.argv[0], *args])',
            'shlex.join([sys.argv[0], "--filter-define-error", *args])'))
        result = self.run_driver(COCCI, self.source)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Implicit Coccinelle configuration", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_macro_error_filters_cannot_hide_incomplete_analysis(self):
        for flags in ("--filter-define-error", "--filter-msg-define-error", "--filter-msg"):
            for metadata in (False, True):
                with self.subTest(flags=flags, metadata=metadata):
                    self.rule.write_text((f"// Options: {flags}\n" if metadata else "")
                                         + "virtual report\n@r@\n@@\nprobe(...);\n")
                    result = self.run_driver(
                        COCCI, self.source,
                        env=dict(self.env, SPflags="" if metadata else flags))
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("frontend diagnostics must remain visible", result.stderr)
                    self.assertFalse(self.calls.exists())

    def test_quiet_options_cannot_hide_frontend_diagnostics(self):
        self.rule.write_text("// Options: --very-quiet\nvirtual report\n@r@\n@@\nprobe(...);\n")
        result = self.run_driver(
            COCCI, self.source,
            env=dict(self.env, SPflags="--quiet", FIXTURE_EMPTY="1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        call = self.invocations()[-1]
        self.assertNotIn("--quiet", call)
        self.assertNotIn("--very-quiet", call)
        for option in ("--parse-error-msg", "--disable-worth-trying-opt"):
            self.assertIn(option, call)

    @unittest.skipUnless(SPATCH, "spatch is not installed")
    def test_real_parse_error_with_native_zero_status_fails_coverage(self):
        self.rule.write_text("virtual report\n@r@\n@@\nuse(...);\n")
        self.source.write_text("int broken( {\n")
        before = {path: path.read_bytes() for path in (self.rule, self.source)}
        result = self.run_driver(COCCI, self.source,
                                  env=dict(self.env, spatch=SPATCH))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("parse error", result.stdout)
        reports = list((self.root / ".osa-k").glob("*.workers-*/*/groups.json.zst"))
        self.assertEqual(len(reports), 1)
        report, = json.loads(zstd.decompress(reports[0].read_bytes()))
        self.assertEqual(report["native_status"], 0)
        self.assertFalse(report["complete"])
        self.assertFalse(report["missing"])
        for path, content in before.items():
            self.assertEqual(path.read_bytes(), content)

    @unittest.skipUnless(SPATCH, "spatch is not installed")
    def test_real_progress_with_error_words_is_not_a_frontend_failure(self):
        self.rule.write_text("virtual report\n@r@\n@@\nuse(...);\n")
        source = self.source.with_name("timeout.c")
        source.write_text("void timeout(void) { use(); }\n")
        result = self.run_driver(COCCI, source,
                                  env=dict(self.env, spatch=SPATCH))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("HANDLING: src/core/timeout.c", (self.root / ".osa-k/cocci_kernel.log").read_text())
        self.assertNotIn("trying function: timeout:", result.stdout)
        self.assertNotIn("analysis is incomplete", result.stderr)

    def test_spatch_file_group_errors_cannot_report_success(self):
        self.init_repository()
        result = self.run_driver(
            COCCI, env=dict(self.env, FIXTURE_HIDDEN_ERROR="1"),
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("An error occurred", result.stderr)
