"""Exercise managed drivers in a temporary project."""

from compression import zstd
import json
import shutil
import subprocess
import unittest

from osa_k.reporting.audit import audit
from tests.fixtures.managed import ManagedProject, validate_report
from tests.requirements import requires_cppcheck


class Drivers(ManagedProject):
    def test_literal_all_never_becomes_a_successful_empty_file_selection(self):
        for tool in ("cppcheck", "coccicheck"):
            with self.subTest(tool=tool):
                self.assertIn("Omit 'all'", self.invoke(tool, "all", status=2))
        self.assertFalse(self.logs.exists())

    def test_jobs_rejected_before_project_execution(self):
        for value in ("0", "-1", "two"):
            with self.subTest(value=value):
                self.assertIn("positive integer", self.invoke("all", "--jobs", value, status=2))
        self.assertFalse(self.logs.exists())

    def test_root_scope(self):
        from osa_k.integration.scope import Scope

        (self.root / "top.c").touch()
        subprocess.run(["git", "add", "top.c"], cwd=self.root, check=True)
        (self.root / "untracked.c").touch()
        scope = Scope(
            self.root,
            dict(
                source_roots=["."],
                source_suffixes=[".c"],
                exclude_files=[],
                exclude_directories=[],
                extra_exclusions_env="SKIP_DIRS",
            ),
        )
        self.assertEqual(scope.tracked(), [self.root / "src/unit.c", self.root / "top.c"])
        self.assertIn("untracked.c", scope.source_names(untracked=True))

    def test_job_limit_cannot_control_source_selection(self):
        path = self.root / "settings/project.json"
        project = json.loads(path.read_text())
        project["exclude_directories"] = [dict(glob="**/vendor", reason="Imported", unless_env="BUILD_JOBS=8")]
        path.write_text(json.dumps(project))
        self.env["BUILD_JOBS"] = "8"
        error = self.invoke("coccicheck", "--jobs", "2", "--require-coverage", status=2)
        self.assertIn("OSA-K controls BUILD_JOBS", error)
        self.assertFalse(self.logs.exists())

    def test_coccinelle(self):
        (self.root / "probe.cocci").write_bytes(b"virtual report\r\n@@\r\n@@\r\n...\r\n")
        (self.root / "builtins.h").touch()
        self.env.update(cocci=str(self.root / "probe.cocci"), BUILD_JOBS="1", COCCINELLE_DIR=str(self.root))
        self.executable(
            "spatch",
            """
            import os, shlex, sys
            if "--version" in sys.argv:
                print("spatch version 1.2")
            elif "--help" in sys.argv:
                print("--macro-file-builtins file (default=" + os.path.abspath("builtins.h") + ")")
            elif "--print-options-only" in sys.argv:
                print("options:", shlex.join(sys.argv))
            else:
                print("OSA_K_COCCI_STARTED")
                if not os.getenv("OMIT_INPUT"):
                    print("HANDLING: src/unit.c")
                    if os.getenv("HEADER_LIMIT"):
                        print("parse error")
                        print(" = error in src/api.h; set verbose_parsing for more info")
                        print("BAD:!!!!! #define PRIVATE static")
                    if os.getenv("REPORT"):
                        print(os.environ["REPORT"])
                print("OSA_K_COCCI_COMPLETE")
        """,
        )
        rules = self.root / "rules"
        rules.mkdir()
        shutil.copy(self.env.pop("cocci"), rules)
        self.env["COCCINELLE_DIR"] = str(rules)
        baseline = self.root / "baseline"
        self.invoke("coccicheck", "--run-dir", baseline)
        unsupported = rules / "api/patch.cocci"
        unsupported.parent.mkdir()
        unsupported.write_text("virtual patch\n")
        current = self.root / "current"
        self.invoke("coccicheck", "--run-dir", current)
        unsupported.unlink()
        observed = audit("coccicheck", current, baseline)
        self.assertEqual(observed["coccinelle"]["skipped_rules"],
                         [dict(rule="api/patch.cocci", reason="no_report_mode")])
        self.assertEqual(observed["comparison"]["skipped_rules"], dict(added=["api/patch.cocci"], removed=[]))
        self.assertEqual(audit("coccicheck", baseline, current)["comparison"]["skipped_rules"]["removed"],
                         ["api/patch.cocci"])
        external = "../sdk/api.mod.c"
        absolute = str((self.root / external).resolve())
        self.env["REPORT"] = "\n".join(f"{name}:1:1: example" for name in
                                       (external, absolute, "src/ignored.mod.c"))
        self.invoke("coccicheck", "--run-dir", self.root / "external", status=1)
        evidence = self.root / "external/reports/coccicheck/findings.json.zst"
        rows = json.loads(zstd.decompress(evidence.read_bytes()))["findings"]
        self.assertEqual([(row["file"], row["external_file"]) for row in rows],
                         [(None, external), (None, absolute)])
        (self.root / "src/unit.c").write_text("/* coccinelle-suppress-file probe ; whole file */\n"
                                             "/* coccinelle-suppress probe ; local */\nint value;\n")
        self.env["REPORT"] = "src/unit.c:3:2-5: example"
        before = set(self.logs.glob("reports/run-*/reports/coccicheck"))
        self.invoke("coccicheck", "--audit")
        directory, = set(self.logs.glob("reports/run-*/reports/coccicheck")) - before
        validate_report(directory)
        data = audit("coccicheck", directory.parents[1])
        self.assertEqual(data["states"], {"applied": 1, "shadowed": 1})
        self.assertEqual(data["overlaps"][0]["shared_hits"], 1)
        self.assertEqual(data["counts"]["suppressed"], 1)
        row, = json.loads(zstd.decompress((directory / "findings.json.zst").read_bytes()))["findings"]
        self.assertEqual((row["column"], row["end_column"], row["reason"]), (2, 5, "whole file"))
        before = set(self.logs.glob("reports/run-*/reports/coccicheck"))
        (self.root / "src/api.h").write_text("#define PRIVATE static\n")
        self.env["HEADER_LIMIT"] = "1"
        self.invoke("coccicheck", str(self.root / "src/unit.c"))
        del self.env["HEADER_LIMIT"]
        (self.root / "src/api.h").unlink()
        partial, = set(self.logs.glob("reports/run-*/reports/coccicheck")) - before
        info = audit("coccicheck", partial.parents[1])
        self.assertFalse(info["full"])
        limit, = info["coccinelle"]["coverage_limits"]
        self.assertEqual(limit["file"], "src/api.h")
        inventory = json.loads((partial / "sources.json").read_bytes())
        self.assertEqual(inventory["selected"], ["src/unit.c"])
        self.assertEqual(inventory["completed"], ["src/unit.c"])
        manifest = partial / "run.json"
        run = json.loads(manifest.read_bytes())
        for selection in ({"mode": "full", "files": ["src/unit.c"]}, {"mode": "unexpected"},
                          {"mode": "full", "base": ""}):
            manifest.write_text(json.dumps(dict(run, selection=selection)))
            with self.assertRaisesRegex(ValueError, "checksum"):
                audit("coccicheck", partial.parents[1])
        self.env["OMIT_INPUT"] = "1"
        self.invoke("coccicheck", status=2)

    @unittest.skipUnless(shutil.which("clang") and shutil.which("clang-tidy"), "Clang tools absent")
    def test_in_scope_sources_cannot_pass_with_only_excluded_commands(self):
        entry, = json.loads(self.database.read_text())
        entry.update(file="src/vendor/external.c", arguments=["cc", "-c", "src/vendor/external.c"])
        self.database.write_text(json.dumps([entry]))
        for tool in ("csa", "clang-tidy"):
            with self.subTest(tool=tool):
                output = self.invoke(tool, "--compile-commands", self.database, status=2)
                self.assertIn("no selected C inputs", output)

    @requires_cppcheck("clang", "clang-tidy", "cc")
    def test_all_consumers_share_one_export_and_can_reuse_it_without_project_ops(self):
        (self.root / "src/unit.c").write_text("int main(void) { return 0; }\n")
        settings = self.root / "settings"
        self.select_compilation_tools()
        self.env["BUILD_JOBS"] = "invalid"
        script = settings / "project_ops.py"
        script.write_text("import os\nassert os.environ['BUILD_JOBS'] == '2'\n" + script.read_text())
        self.invoke("all", "--jobs", "2")
        self.env.pop("BUILD_JOBS")
        receipt, = self.logs.glob("reports/run-*/compilation/export.json")
        export = json.loads(receipt.read_text())
        self.assertEqual(export["consumers"], ["clang-tidy", "cppcheck", "csa"])
        records = [json.loads(p.read_text()) for p in self.logs.glob("reports/run-*/reports/*/run.json")]
        self.assertEqual(len(records), 3)
        for record in records:
            self.assertEqual(record["configuration"]["BUILD_JOBS"], "2")
            self.assertEqual(record["coverage"], dict(unit="translation_unit", selected=1,
                                                       completed=1, excluded=0, failed=0))
            self.assertEqual(record["compilation"]["manifest"], str(receipt))
            self.assertEqual(record["compilation"]["origin"], "shared")
        profiles = json.loads(next(self.logs.glob("reports/run-*/reports/cppcheck/artifacts/cppcheck.json")).read_text())["profiles"]
        profile, = [item for item in profiles if item["state"] != "skipped"]
        command = profile["command"]
        self.assertEqual(command[command.index("-j") + 1], "2")
        for tool in ("csa", "clang-tidy"):
            manifest, = self.logs.glob(f"reports/run-*/reports/{tool}/artifacts/{tool}/run-*/{tool}.json")
            self.assertEqual(json.loads(manifest.read_text())["jobs"], 2)
        (settings / "project_ops.py").write_text("raise AssertionError('unexpected build')\n")
        self.invoke("all", "--compile-commands", export["database"])
        self.assertEqual(list(self.logs.glob("reports/run-*/compilation/export.json")), [receipt])
        records = [json.loads(p.read_text()) for p in self.logs.glob("reports/run-*/reports/*/run.json")]
        supplied = [row for row in records if row["compilation"]["origin"] != "shared"]
        self.assertEqual(len(supplied), 3)
        self.assertEqual({row["compilation"]["origin"] for row in supplied}, {"supplied"})

    @unittest.skipUnless(shutil.which("clang"), "Clang is not installed")
    def test_csa(self):
        self.assertIn("1/1 completed commands", self.invoke("csa", "--compile-commands", self.database))
        self.assertIn("1/1 completed commands", self.invoke("csa"))
        export, = self.logs.glob("reports/run-*/compilation/export.json")
        self.assertEqual(json.loads(export.read_text())["scope"], "all")

    @unittest.skipUnless(shutil.which("clang-tidy"), "clang-tidy is not installed")
    def test_tidy(self):
        self.assertIn("1/1 completed commands", self.invoke("clang-tidy", "--compile-commands", self.database))
        self.assertIn("1/1 completed commands", self.invoke("clang-tidy"))
        export, = self.logs.glob("reports/run-*/compilation/export.json")
        self.assertEqual(json.loads(export.read_text())["scope"], "all")

    @requires_cppcheck("cc")
    def test_cppcheck(self):
        self.invoke("cppcheck", "--compile-commands", self.database, "--profile", "module", "src/unit.c")
        self.assertIn("unit.c", next(self.logs.glob("reports/run-*/reports/cppcheck/artifacts/cppcheck.inputs.log")).read_text())
        (self.root / "src/unit.c").write_text("int main(void) { return 0; }\n")
        self.assertIn("Outcome: clean", self.invoke("cppcheck"))
