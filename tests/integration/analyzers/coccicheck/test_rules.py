"""Exercise coccicheck rules in an isolated checkout."""

from compression import zstd
import json
from pathlib import Path

from .fixture import COCCI, CoccicheckCase


class CoccicheckRulesTest(CoccicheckCase):
    def test_colons_in_source_names_do_not_hide_findings_or_turn_progress_into_findings(self):
        name = "src/core/a:12:b.c"
        self.source.rename(self.root / name)
        self.init_repository()
        for message, status in (("", 0), (f"{name}:1:1: issue:2: details", 1)):
            with self.subTest(message=message):
                result = self.run_driver(COCCI, name, env=dict(
                    self.env, FIXTURE_EMPTY="1", FIXTURE_FINDING=message))
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                if message:
                    self.assertIn(f"{name}:1:1:", result.stdout)
                    self.assertIn("issue:2: details", result.stdout)

    def test_exported_comments_cannot_swallow_the_next_hint(self):
        path = self.isolated_settings() / "coccicheck/config.json"
        config = json.loads(path.read_text())
        config["source_macros"] = [dict(file="src/defs.h", name=name, reason="Parser helper.")
                                   for name in ("TRACE", "NEXT")]
        path.write_text(json.dumps(config))
        (self.root / "src/defs.h").write_text(
            '#define TRACE(x) emit("/*", x) /* trace\n * details */\n'
            '#define NEXT(x) unsigned/**/long x // another hint\n')
        self.init_repository()
        result = self.run_driver(COCCI, env=dict(self.env, FIXTURE_EMPTY="1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        call = self.invocations()[0]
        builtins = Path(call[call.index("--macro-file-builtins") + 1]).read_text()
        self.assertEqual([line.rstrip() for line in builtins.splitlines()[-2:]],
                         ['#define TRACE(x) emit("/*", x)', '#define NEXT(x) unsigned long x'])

    def test_variadic_iterator_comments_end_before_following_builtins(self):
        directory = self.isolated_settings() / "coccicheck"
        path = directory / "config.json"
        config = json.loads(path.read_bytes())
        config["source_macros"] = [dict(file="src/defs.h", name="NEXT", reason="Parser helper.")]
        path.write_text(json.dumps(config))
        (directory / "iterators.json").write_text(json.dumps({"src/defs.h": ["WALK", "EACH"]}))
        (self.root / "src/defs.h").write_text(
            '#define WALK(i, ...) for (i = start(__VA_ARGS__); i; i--) /* info\n * details */\n'
            '#define EACH(i, args...) for (i = start("/*", ##args); i; i--) // end\n'
            '#define NEXT(x) if (x)\n')
        self.init_repository()
        result = self.run_driver(COCCI, env=dict(self.env, FIXTURE_EMPTY="1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        call = self.invocations()[0]
        builtins = Path(call[call.index("--macro-file-builtins") + 1]).read_text()
        self.assertEqual([line.rstrip() for line in builtins.splitlines() if line.strip()][-3:], [
            '#define WALK(i, ...) __extension__ for (i = start(__VA_ARGS__); i; i--)',
            '#define EACH(i, args...) __extension__ for (i = start("/*", ##args); i; i--)',
            '#define NEXT(x) if (x)',
        ])

    def test_builtins_use_one_current_source_definition(self):
        path = self.isolated_settings() / "coccicheck/config.json"
        config = json.loads(path.read_text())
        config["source_macros"] = [dict(file="src/defs.h", name="TRACE", reason="Parser helper.")]
        path.write_text(json.dumps(config))
        header = self.root / "src/defs.h"
        definition = "#define TRACE(fmt, ...) \\\n log(fmt, __VA_ARGS__)\n"
        header.write_text(definition + "#define UNRELATED 1\n")
        self.init_repository()
        result = self.run_driver(COCCI, env=dict(self.env, FIXTURE_EMPTY="1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        call = self.invocations()[0]
        builtins = Path(call[call.index("--macro-file-builtins") + 1]).read_text()
        self.assertIn(definition, builtins)
        self.assertNotIn("UNRELATED", builtins)
        for text, error in (("", "Missing"), (definition * 2, "Ambiguous")):
            header.write_text(text)
            result = self.run_driver(COCCI)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f"{error} Coccinelle macro", result.stdout + result.stderr)

    def test_missing_empty_and_incompatible_rules_fail_before_analysis(self):
        self.init_repository()
        for directory in (self.rules / "missing", self.root / "empty rules"):
            if directory.name == "empty rules":
                directory.mkdir()
            with self.subTest(directory=directory):
                result = self.run_driver(
                    COCCI, env=dict(self.env, COCCINELLE_DIR=str(directory)),
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("Coccinelle rules", result.stderr)
                self.assertFalse(self.calls.exists())
        self.rule.write_text("// Requires: 99.0.0\nvirtual report\n@r@\n@@\nprobe(...);\n")
        result = self.run_driver(COCCI)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("requires spatch 99.0.0", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_unsupported_report_rules_are_counted_and_all_skipped_is_an_error(self):
        self.init_repository()
        unsupported = self.rules / "patch-only.cocci"
        unsupported.write_text("virtual patch\n")
        result = self.run_driver(COCCI)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("report mode is not supported", result.stderr)
        self.assertIn("1 unsupported rules skipped", result.stderr)
        self.assertEqual(len(self.invocations()), 1)
        call = self.invocations()[0]
        self.assertTrue(Path(call[call.index("--cocci-file") + 1]).name.endswith(self.rule.name))
        self.rule.unlink()
        self.calls.unlink()
        result = self.run_driver(COCCI)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("No Coccinelle rules support", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_missing_tool_rule_or_input_fails(self):
        for variables, args in (({"spatch": "missing-spatch"}, ()),
                                ({"cocci": str(self.rules / "missing.cocci")}, ()),
                                ({}, ("src/missing.c",))):
            with self.subTest(variables=variables, args=args):
                result = self.run_driver(COCCI, *args,
                                          env=dict(self.env, **variables))
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(self.calls.exists())

    def test_vendor_can_be_explicitly_included(self):
        source = self.root / "src/vendor/sample.c"
        source.parent.mkdir()
        source.write_text("/* Vendor fixture */\n")
        for include in ("0", "1"):
            with self.subTest(include=include):
                self.calls.unlink(missing_ok=True)
                result = self.run_driver(
                    COCCI, "src/vendor/sample.c",
                    env=dict(self.env, INCLUDE_VENDOR=include),
                )
                self.assertEqual(result.returncode, int(include), result.stdout + result.stderr)
                self.assertEqual(self.calls.exists(), include == "1")

    def test_sources_are_preserved_and_vendor_and_generated_files_are_excluded(self):
        vendor = self.root / "src/vendor/vendor.c"
        vendor.parent.mkdir()
        vendor.write_text("/* Vendor fixture. */\n")
        generated = self.root / "src/generated.mod.c"
        generated.write_text("/* Generated fixture. */\n")
        self.init_repository()
        before = {p: p.read_bytes() for p in (self.source, vendor, generated)}
        index = self.git("write-tree")
        result = self.run_driver(COCCI)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        files = self.selected_files()
        self.assertTrue(any(p.endswith("core/sample.c") for p in files))
        self.assertFalse(any("vendor" in p or p.endswith(".mod.c") for p in files))
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertEqual(index, self.git("write-tree"))

    def test_rule_findings_block_full_and_selected_runs(self):
        self.init_repository()
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        env = dict(self.env, cocci=str(self.rule))
        for script, args, log in (
            (COCCI, (), "cocci_kernel.log"),
            (COCCI, ("src/core/sample.c",), "cocci_kernel.log"),
        ):
            with self.subTest(script=script, args=args):
                result = self.run_driver(script, *args, env=env)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("fixture finding", result.stdout)
                self.assertIn("reported findings", result.stderr)
                self.assertIn("fixture finding",
                              (self.root / ".osa-k" / log).read_text())

    def test_ambient_kbuild_variables_do_not_switch_to_checker_mode(self):
        self.init_repository()
        env = dict(self.env, C="2", mode="patch", debug_file=str(self.root / "ignored"))
        result = self.run_driver(COCCI, env=env)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("report", self.invocations()[0])
        self.assertFalse((self.root / "ignored").exists())

    def test_excluded_vendor_findings_do_not_fail_the_check(self):
        message = "fixture finding\fsee: src/core/sample.c:3:4: details"
        report = f"src/vendor/vendor.h:1:1-5: {message}"
        for include in ("0", "1"):
            with self.subTest(include=include):
                result = self.run_driver(
                    COCCI, str(self.source),
                    env=dict(self.env, INCLUDE_VENDOR=include, FIXTURE_FINDING=report))
                self.assertEqual(result.returncode, int(include), result.stdout + result.stderr)
                self.assertIn(f"{include} active findings", result.stdout)
                self.assertEqual(message in result.stdout, include == "1")
                self.assertIn(report, (self.root / ".osa-k/cocci_kernel.log").read_text())

    def test_clean_reports_succeed_in_full_and_selected_runs(self):
        self.init_repository()
        self.source.write_text(self.source.read_text() + "/* Changed. */\n")
        for script, args in ((COCCI, ()),
                             (COCCI, (str(self.source),))):
            with self.subTest(script=script, args=args):
                result = self.run_driver(script, *args,
                                          env=dict(self.env, FIXTURE_EMPTY="1"))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("reported findings", result.stderr)

    def test_worker_keeps_native_report(self):
        result = self.run_driver(COCCI, "src/core/sample.c")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("fixture finding", result.stdout)
        call = self.invocations()[-1]
        directory = Path(call[call.index("--file-groups") + 1]).parent
        self.assertEqual(directory.parent, self.root / ".osa-k")
        logs = sorted(directory.glob("*/worker-*.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn("fixture finding", logs[0].read_text())
        receipt, = json.loads(zstd.decompress((logs[0].parent / "groups.json.zst").read_bytes()))
        self.assertEqual(receipt["native_status"], 0)

    def test_unrepresentable_input_name_is_an_error(self):
        source = self.source.with_name("line\nbreak.c")
        self.source.rename(source)
        result = self.run_driver(COCCI, str(source))
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("cannot represent", result.stderr)
        self.assertFalse(self.calls.exists())
