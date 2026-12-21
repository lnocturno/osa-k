"""Audit saved evidence after the checkout and working tree have changed."""

import hashlib
from compression import zstd
import json
import shutil
import subprocess
import sys
import unittest

from jsonschema import Draft202012Validator

from tests.fixtures.driver import DriverTest
from tests.fixtures.managed import ManagedProject, reindex, validate_report
from tests.fixtures.project import KIT


class SubmodulePolicy(DriverTest):
    def setUp(self):
        super().setUp()
        self.init_repository()
        vendor = self.root / "src/vendor"
        vendor.mkdir()
        self.git("-C", str(vendor), "init", "-q", "--template=")
        (vendor / "api.h").write_text("/* cppcheck-suppress variableScope ; External API. */\n"
                                      "/* csa-suppress core.NullDereference ; External API. */\n"
                                      "int cursor;\n")
        self.git("-C", str(vendor), "add", "-f", "api.h")
        self.git("-C", str(vendor), "commit", "-qm", "add API")
        revision = self.git("-C", str(vendor), "rev-parse", "HEAD")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{revision},src/vendor")
        metadata = (self.root / ".git").rename(self.root / "metadata")
        self.env.update(GIT_DIR=str(metadata), GIT_WORK_TREE=str(self.root),
                        GIT_INDEX_FILE=str(metadata / "index"))

    def test_declarations_use_the_opted_in_index(self):
        for tool in ("cppcheck", "csa"):
            for enabled, expected in (("0", []), ("1", ["src/vendor/api.h"])):
                with self.subTest(tool=tool, enabled=enabled):
                    result = subprocess.run(
                        [KIT / "osa-k", "policy", "exceptions", tool, "--format", "json"],
                        cwd=self.root, env=dict(self.env, INCLUDE_VENDOR=enabled),
                        capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    policy, = json.loads(result.stdout)
                    self.assertEqual([item["file"] for item in policy["inline_exceptions"]], expected)

    @unittest.skipUnless(shutil.which("clang"), "Clang absent")
    def test_csa_validates_and_matches_a_submodule_checker(self):
        manifest = self.isolated_settings() / "project.json"
        config = json.loads(manifest.read_bytes())
        config["targets"] = {"driver": "kernel"}
        manifest.write_text(json.dumps(config))
        header = self.root / "src/vendor/api.h"
        header.write_text("static int bad(void) {\n"
                          "    int *p = 0;\n"
                          "    /* csa-suppress core.NullDereference ; Fixture. */\n"
                          "    return *p;\n}\n")
        self.source.write_text('#include "../vendor/api.h"\nint f(void) { return bad(); }\n')
        database = self.root / "db.json"
        database.write_text(json.dumps([dict(directory=str(self.root), file=str(self.source),
                                             arguments=["cc", "-c", str(self.source)])]))
        self.env["INCLUDE_VENDOR"] = "1"
        result = self.run_driver("csa", "--scope", "driver", "--compile-commands", database)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("source exception matches: 1", result.stdout)
        header.write_text(header.read_text().replace("core.NullDereference", "core.Misspelled"))
        result = self.run_driver("csa", "--scope", "driver", "--compile-commands", database)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("unknown or disabled CSA checker core.Misspelled", result.stdout)


class CheckpatchAudit(ManagedProject):
    def setUp(self):
        super().setUp()
        self.env["CHECKPATCH_PATH"] = str(self.root)
        self.source = self.root / "src/unit.c"
        self.source.write_text(
            "/* checkpatch-suppress-file SPACING ; generated code */\n"
            "/* checkpatch-suppress SPACING ; duplicate justification */\n"
            "int  value;\n"
            "/* checkpatch-suppress CAMELCASE ; public api */\n"
            "int sampleName;\n"
            "/* checkpatch-suppress VOLATILE ; hardware */\n"
            "volatile int flag;\n"
        )
        self.warning = "WARNING:SPACING: two spaces\n#3: FILE: src/unit.c:3:\n+int  value;\n\n"
        self.patch = "CHECK:PATCH_STYLE: update documentation\n#9: \nnew file mode 100644\n\n"

    def run_report(self, *args, copies=1, patch=False, status=0, native=1):
        output = self.warning * copies + (self.patch if patch else "")
        output += f"total: 0 errors, {copies} warnings, {int(patch)} checks, 7 lines checked\nsrc/unit.c has no obvious style problems and is ready for submission."
        self.executable("checkpatch.pl", f"import sys\nprint({output!r})\nsys.exit({native})")
        before = set(self.logs.glob("reports/run-*/reports/checkpatch"))
        self.invoke("checkpatch", *args, status=status)
        directory, = set(self.logs.glob("reports/run-*/reports/checkpatch")) - before
        for kind in ("findings", "sources"):
            schema = json.loads((KIT / f"schemas/{kind}.schema.json").read_bytes())
            Draft202012Validator.check_schema(schema)
            data = (json.loads(zstd.decompress((directory / "findings.json.zst").read_bytes()))
                    if kind == "findings" else json.loads((directory / "sources.json").read_bytes()))
            Draft202012Validator(schema).validate(data)
        return directory

    def audit(self, directory, *extra, status=0):
        proc = subprocess.run(
            [sys.executable, "-B", KIT / "osa-k", "policy", "audit", "checkpatch",
             "--run", directory.parents[1], "--format", "json", *extra],
            cwd=self.root.parent, env=self.env, text=True, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, status, proc.stdout + proc.stderr)
        if status:
            self.assertEqual(proc.stdout, "")
            self.assertNotIn("Traceback", proc.stderr)
            return proc.stderr
        data = json.loads(proc.stdout)
        schema = json.loads((KIT / "schemas/audit.schema.json").read_bytes())
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(data)
        return data

    def test_symbol_declaration_is_valid_audit_evidence(self):
        self.source.write_text("/* checkpatch-suppress-symbol CAMELCASE symbolName=abiField ; ABI */\n"
                               "int abiField;\n")
        directory = self.run_report("--audit", copies=0, native=0)
        validate_report(directory)
        entries = self.audit(directory)["declarations"]
        self.assertCountEqual([(row["scope"], row["rule"]) for row in entries],
                              [("symbol", "CAMELCASE"), ("layout", "CONSTANT_COMPARISON")])

    def test_exact_matches_and_overlaps_survive_checkout_changes(self):
        directory = self.run_report(patch=True, status=1)
        self.source.unlink()
        (self.root / "settings/project.json").unlink()
        evidence = json.loads(zstd.decompress((directory / "findings.json.zst").read_bytes()))
        warning, patch = evidence["findings"]
        self.assertEqual(warning["matches"], ["source/current/src/unit.c:1", "source/current/src/unit.c:2"])
        self.assertEqual(warning["reason"], "generated code")
        self.assertEqual((warning["file"], warning["line"], warning["context"]), ("src/unit.c", 3, ["+int  value;"]))
        self.assertEqual((patch["rule"], patch["severity"], patch["file"]), ("PATCH_STYLE", "check", None))
        self.assertFalse(patch["suppressed"])
        data = self.audit(directory)
        self.assertEqual(data["states"], {"applied": 1, "shadowed": 1, "deduplication_possible": 1,
                                          "unused_candidate": 2})
        self.assertEqual(data["overlaps"], [{"ids": warning["matches"], "shared_hits": 1}])
        self.assertEqual(data["file_exceptions"], warning["matches"][:1])
        self.assertEqual(data["by_component"]["src"]["suppressed"], 1)
        self.assertEqual(data["by_rule"]["PATCH_STYLE"]["active"], 1)

    def test_partial_run_compares_multiplicity_without_claiming_unused_exceptions(self):
        first = self.run_report()
        second = self.run_report("src/unit.c", copies=2)
        data = self.audit(second, "--baseline", first.parents[1])
        self.assertFalse(data["full"])
        self.assertIn("explicit_file_contents", data["reproduction"]["gaps"])
        self.assertEqual(data["states"]["partial"], 3)
        self.assertNotIn("unused_candidate", data["states"])
        comparison = data["comparison"]
        self.assertEqual(comparison["delta"]["suppressed"], 1)
        self.assertIn("selection", comparison["differences"])
        change, = comparison["changes"]
        self.assertEqual((change["state"], change["before"], change["after"]), ("suppressed", 1, 2))

    def test_missing_evidence_checksums_identify_the_invalid_record(self):
        directory = self.run_report()
        path = directory / "run.json"
        run = json.loads(path.read_bytes())
        del run["evidence_sha256"]
        path.write_text(json.dumps(run))
        reindex(directory)
        for reader in (self.verify, self.audit):
            with self.subTest(reader=reader.__name__):
                error = reader(directory, status=2)
                self.assertIn("checkpatch run.json", error)
                self.assertIn("evidence_sha256", error)

    def test_refuse_contradictory_evidence_even_with_matching_digests(self):
        directory = self.run_report()
        manifest = directory / "run.json"
        data = json.loads(manifest.read_bytes())
        for name, changes in (("sources", {"excluded": ["src/unit.c"]}),
                              ("findings", {"native_counts": {"total": 42}})):
            relative = "findings.json.zst" if name == "findings" else "sources.json"
            path = directory / relative
            saved = path.read_bytes()
            raw = zstd.decompress(saved) if name == "findings" else saved
            edited = json.dumps(json.loads(raw) | changes).encode()
            path.write_bytes(zstd.compress(edited) if name == "findings" else edited)
            original = data["evidence_sha256"][relative]
            data["evidence_sha256"][relative] = hashlib.sha256(path.read_bytes()).hexdigest()
            manifest.write_text(json.dumps(data))
            reindex(directory)
            self.audit(directory, status=2)
            data["evidence_sha256"][relative] = original
            path.write_bytes(saved)

    def test_reject_incomplete_inconsistent_or_stale_reports(self):
        failed = self.run_report(native=7, status=2)
        self.assertIn("complete", self.audit(failed, status=2))
        directory = self.run_report()
        run = directory / "run.json"
        saved = run.read_bytes()
        for change in ({"findings": 7}, {"findings": False}, {"driver_status": 2},
                       {"selection": {"mode": "diff"}}):
            with self.subTest(change=change):
                run.write_text(json.dumps(json.loads(saved) | change))
                self.assertIn("checksum", self.audit(directory, status=2))
        run.write_bytes(saved)
        for name in ("policy.json", "sources.json", "findings.json.zst"):
            path = directory / name
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            self.assertIn("checksum", self.audit(directory, status=2))
            path.write_bytes(original)

    def test_layout_and_source_suppression_share_one_native_occurrence(self):
        line = "int " + "x" * 100 + ";"
        self.source.write_text("/* checkpatch-suppress LONG_LINE ; stable public name */\n" + line + "\n")
        path = self.root / "settings/checkpatch/config.json"
        config = json.loads(path.read_bytes())
        config["line_layouts"] = [dict(rule="LONG_LINE", file_glob="src/*",
                                       source_pattern=line, reason="Public symbols")]
        path.write_text(json.dumps(config))
        self.warning = f"WARNING:LONG_LINE: long line\n#2: FILE: {self.source}:2:\n+{line}\n\n"
        report = self.audit(self.run_report())
        self.assertEqual(report["counts"]["suppressed"], 1)
        self.assertEqual(report["overlaps"][0]["shared_hits"], 1)
        self.assertEqual(report["states"]["shadowed"], 1)

    def verify(self, directory, *extra, status=0):
        proc = subprocess.run(
            [sys.executable, "-B", KIT / "osa-k", "report", "verify", "--run", directory.parents[1],
             "--format", "json", *extra],
            cwd=self.root.parent, env=self.env, text=True, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, status, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        if status == 2:
            self.assertIn(json.loads(proc.stdout)["state"], {"invalid", "incomplete", "expectation_failed"})
            return proc.stderr
        return json.loads(proc.stdout)["runs"]["checkpatch"]

    def test_git_warning_prevents_clean_verification_and_reproduction(self):
        self.warn_on_git_status()
        directory = self.run_report()
        self.assertFalse(self.verify(directory)["project_info"]["clean"])
        status = json.loads((directory / "run.json").read_bytes())["project_info"]["worktree"]
        self.assertEqual((status["status"], status["output"]), (0, ""))
        self.assertIn("could not open directory", status["stderr"])
        self.assertIn("clean project_info worktree", self.verify(directory, "--require-clean-worktrees", status=2))
        self.assertIn("project_info_worktree", self.audit(directory)["reproduction"]["gaps"])

    def test_verify_offline_preserves_findings_and_enforces_identity(self):
        directory = self.run_report(patch=True, status=1)
        (self.root / "settings/project.json").unlink()
        run = self.verify(directory, "--analyzer", "checkpatch", "--project", "sample",
                          "--mode", "full", "--require-coverage", status=1)
        saved = json.loads((directory / "run.json").read_bytes())
        for field in ("project", "analyzer", "invocation_id", "config_dir", "cwd", "coverage", "findings"):
            self.assertEqual(run[field], saved[field])
        self.assertNotIn("command", run)
        self.assertEqual(run["diagnostics"]["examples"], [])
        example, = self.verify(directory, "--examples", "1", status=1)["diagnostics"]["examples"]
        self.assertEqual(example["active_occurrences"], 1)
        for option, value in (("--project", "other"), ("--mode", "diff"), ("--analyzer", "csa"), ("--base", "a")):
            self.verify(directory, option, value, status=2)
        (directory / "findings.json.zst").write_text("{}")
        self.assertIn("checksum", self.verify(directory, status=2))

    def test_managed_result_identifies_just_this_invocation_and_audits_findings(self):
        self.run_report()
        path = self.logs / "reports/run-explicit/result.json"
        directory = self.run_report("--audit", "--run-dir", path.parent, "--require-coverage", patch=True, status=1)
        result = json.loads(path.read_bytes())
        Draft202012Validator(json.loads((KIT / "schemas/result.schema.json").read_bytes())).validate(result)
        self.assertEqual(result["status"], 1)
        self.assertEqual(result["reports"][0]["directory"], "reports/checkpatch")
        self.assertEqual(json.loads((directory / "audit.json").read_bytes()), self.audit(directory))
        self.invoke("checkpatch", "--run-dir", path.parent, status=2)
        self.assertEqual(result, json.loads(path.read_bytes()))

    def test_missing_worker_selection_invalidates_audit_and_verification(self):
        directory = self.run_report()
        source = directory / "sources.json"
        data = json.loads(source.read_bytes())
        del data["selection"]
        source.write_text(json.dumps(data))
        path = directory / "run.json"
        run = json.loads(path.read_bytes())
        run["evidence_sha256"]["sources.json"] = hashlib.sha256(source.read_bytes()).hexdigest()
        path.write_text(json.dumps(run))
        reindex(directory)
        self.audit(directory, status=2)
        self.assertIn("selection", self.verify(directory, status=2))

    def test_diff_pins_the_base_and_can_require_positive_coverage(self):
        subprocess.run(["git", "-c", "user.name=Sample", "-c", "user.email=sample@example.org",
                        "commit", "-qam", "fixture"], cwd=self.root, check=True)
        base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()
        report = self.run_report("--base", "HEAD")
        self.assertEqual(self.verify(report, "--base", base, "--mode", "diff", "--commit", base)["outcome"], "skipped")
        self.verify(report, "--commit", "0" * 40, status=2)
        self.verify(report, "--kit-commit", "0" * 40, status=2)
        self.verify(report, "--require-clean-worktrees", status=2)
        self.verify(report, "--require-full", status=2)
        self.verify(report, "--base", "HEAD", status=2)
        self.verify(report, "--require-coverage", status=2)
        failed = self.run_report("--base", base, "--require-coverage", status=2)
        self.assertIn("positive coverage", (failed / "summary.log").read_text())
        self.verify(failed, status=2)
