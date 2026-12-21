"""Use native Cppcheck and GCC on disjoint primary and dependency inputs."""

from compression import zstd
import hashlib
import json
import shutil
import subprocess

from tests.fixtures.managed import ManagedProject, reindex, validate_report
from tests.fixtures.project import KIT
from tests.requirements import requires_cppcheck

HEADER = "static inline int helper(int n) { return n+1; }\n"
INCLUDE = '#include "../src/api.h"\n'
CALL = "int consumer(void) { return helper(1); }\n"
DEPENDENCY = "vendor/consumer.c"
EXPORT = """
import json, sys
from pathlib import Path
scope, output, log = sys.argv[1:]
actions = []
for name, flags in json.loads(Path("inputs.json").read_text()):
    argv = ["gcc", "-std=c17", "-O2", *flags, "-c", name, "-o", "preserve.o"]
    actions.append(dict(target="driver", entry=dict(file=name, directory=str(Path.cwd()), arguments=argv)))
Path(log).write_text("Fixture export")
Path(output).write_text(json.dumps(dict(scope=scope, commands=actions)))
"""


@requires_cppcheck("gcc")
class CallContextTest(ManagedProject):
    def setUp(self):
        super().setUp()
        settings = self.root / "settings"
        config = settings / "cppcheck/config.json"
        policy = json.loads(config.read_bytes())
        policy["profiles"][0]["call_context"] = [DEPENDENCY]
        config.write_text(json.dumps(policy))
        (settings / "project_ops.py").write_text(EXPORT)
        self.header = self.root / "src/api.h"
        self.header.write_text(HEADER)
        self.main = self.root / "src/unit.c"
        self.main.write_text(INCLUDE + "int main(void) { return 0; }\n")
        self.dep = self.root / DEPENDENCY
        self.dep.parent.mkdir()
        self.dep.write_text(INCLUDE + CALL)
        (self.root / "preserve.o").write_bytes(b"untouched")
        subprocess.run(["git", "add", "src", "vendor"], cwd=self.root, check=True)
        self.inputs = [["src/unit.c", []], [DEPENDENCY, []]]

    def scan(self, name, status=0, *args):
        (self.root / "inputs.json").write_text(json.dumps(self.inputs))
        self.run_dir = self.root / name
        output = self.invoke("cppcheck", *args, "--run-dir", self.run_dir, "--jobs", "2",
                             "--audit", "--require-coverage", status=status)
        self.report = self.run_dir / "reports/cppcheck"
        self.sources = json.loads((self.report / "sources.json").read_bytes())
        self.primary, = self.sources["compilation"]["inputs"]
        self.findings = json.loads(zstd.decompress((self.report / "findings.json.zst").read_bytes()))
        if status != 2:
            validate_report(self.report)
        self.assertEqual((self.root / "preserve.o").read_bytes(), b"untouched")
        return output

    def cli(self, *args, status=0):
        proc = subprocess.run([KIT / "osa-k", *args], cwd=KIT, env=self.env, text=True, timeout=30,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(proc.returncode, status, proc.stdout)
        return proc.stdout

    def test_primary_dependency_then_no_caller(self):
        self.main.write_text(INCLUDE + "int main(void) { return helper(1); }\n")
        self.dep.write_text(INCLUDE)
        self.scan("primary")
        self.assertEqual(self.findings["findings"], [])
        self.main.write_text(INCLUDE + "int main(void) { return 0; }\n")
        self.dep.write_text(INCLUDE + CALL)
        self.scan("dependency")
        self.assertEqual(self.sources["selected"], ["src/unit.c"])
        self.assertEqual(self.sources["completed"], ["src/unit.c"])
        self.assertEqual(self.primary["completed"], [0])
        context = self.primary["call_context"]
        self.assertEqual(context["completed"], [1])
        self.assertEqual(context["selected"], [1])
        folder = self.report / "artifacts" / context["directory"]
        self.assertIn("<symbol>helper</symbol>", (folder / "analysis.xml").read_text())
        occurrence, = self.findings["findings"]
        self.assertTrue(occurrence["suppressed"])
        decision = self.findings["declarations"][occurrence["matches"][0]]
        self.assertEqual((decision["file"], decision["symbol"]), ("src/api.h", "helper"))
        self.assertEqual(decision["calls"][0]["source"], DEPENDENCY)
        self.assertEqual(decision["calls"][0]["line"], 2)
        self.dep.write_text(INCLUDE + CALL.replace("helper(1)", "0"))
        self.scan("removed", 1)
        self.assertEqual(self.findings["counts"]["active"], 1)
        self.assertFalse(self.findings["findings"][0]["suppressed"])

    def test_only_calls_to_the_reported_definition_count(self):
        (self.dep.parent / "other.h").write_text(HEADER.replace("n+1", "n*3"))
        cases = dict(local=HEADER + CALL, other='#include "other.h"\n' + CALL,
                     declaration="extern int helper(int);\n" + CALL,
                     disabled=INCLUDE + "#ifdef __clang__\n" + CALL + "#endif\n",
                     address=INCLUDE + "int (*address)(int) = helper;\n")
        for name, body in cases.items():
            with self.subTest(case=name):
                self.dep.write_text(body)
                self.scan(name, 1)
                self.assertEqual(self.findings["counts"]["active"], 1)

    def test_repeated_actions_alias_and_unrelated_finding(self):
        self.header.write_text(HEADER + HEADER.replace("helper", "orphan"))
        (self.dep.parent / "alias.h").symlink_to("../src/api.h")
        self.dep.write_text('#include "alias.h"\n#if ENABLE\n' + CALL + "#endif\n")
        self.inputs.extend([[DEPENDENCY, ["-DENABLE=1"]]])
        self.scan("repeated", 1)
        self.assertEqual(self.primary["call_context"]["completed"], [1, 2])
        self.assertEqual(self.sources["coverage"]["completed"], 1)
        decision, = self.findings["declarations"].values()
        self.assertEqual(decision["calls"][0]["index"], 2)
        self.assertEqual(decision["file"], "src/api.h")
        self.assertEqual(self.findings["counts"]["active"], 1)
        self.assertIn("orphan", next(row["message"] for row in self.findings["findings"] if not row["suppressed"]))

    def test_missing_action_and_unverified_database(self):
        self.inputs.pop()
        self.assertIn("Missing call_context commands", self.scan("missing", 2))
        self.assertEqual(self.primary["call_context"]["missing"], [DEPENDENCY])
        self.assertEqual(self.primary["completed"], [0])
        self.assertEqual(self.findings["counts"]["active"], 1)
        self.assertIn("verified compilation manifest",
                      self.scan("unverified", 2, "--compile-commands", self.database))
        self.scan("single", 0, "src/unit.c")
        self.assertNotIn("call_context", self.primary)

    def test_frontend_and_changed_preprocessor_input_are_incomplete(self):
        for name, body in (("error", "#error unsupported\n"), ("changed", CALL)):
            with self.subTest(case=name):
                self.dep.write_text(INCLUDE + "#ifdef __NO_INLINE__\n" + body + "#endif\n")
                output = self.scan(name, 2)
                self.assertIn("call_context", output)
                self.assertEqual(self.primary["call_context"]["completed"], [])
                self.assertEqual(self.findings["counts"]["active"], 1)
        self.main.write_text(self.main.read_text() + "#include <missing_header.h>\n")
        self.dep.write_text(INCLUDE + CALL)
        self.scan("frontend", 2)
        self.assertFalse(self.primary["completed"])
        self.assertTrue(any(f["rule"] == "missingIncludeSystem" for f in self.findings["findings"]))

    def test_header_selection_supplied_export_and_excluded_context(self):
        self.scan("built", 0, "src/api.h")
        self.assertEqual(self.primary["call_context"]["completed"], [1])
        exported = self.run_dir / "compilation"
        self.scan("external", 0, "--compile-commands", exported / "compile_commands.json",
                  "--compile-manifest", exported / "export.json")
        shutil.rmtree(exported)
        self.cli("report", "verify", "--run", self.run_dir, "--require-full")
        (self.report / "artifacts/context-database.json").write_text("[]")
        self.assertIn("checksum", self.cli("report", "verify", "--run", self.run_dir, status=2))
        self.env["SAMPLE_EXCLUDE_DIRS"] = "vendor"
        self.assertIn("Excluded or aliased", self.scan("excluded", 2))

    def test_partial_context_cannot_explain_away_a_finding(self):
        self.inputs.append([DEPENDENCY, ["-DBROKEN"]])
        self.dep.write_text(INCLUDE + CALL + "#ifdef BROKEN\n#error bad configuration\n#endif\n")
        self.scan("partial", 2)
        self.assertEqual(self.primary["call_context"]["selected"], [1, 2])
        self.assertEqual(self.primary["call_context"]["completed"], [1])
        self.assertEqual(self.findings["counts"]["active"], 1)
        self.assertEqual(self.findings["declarations"], {})

    def test_moved_packed_and_damaged_evidence(self):
        self.scan("original")
        moved = self.root / "moved"
        self.run_dir.rename(moved)
        shutil.rmtree(self.root / "src")
        shutil.rmtree(self.root / "vendor")
        packed = self.root / "packed.tar.zst"
        self.cli("report", "pack", "--run", moved, "--output", packed)
        for saved in (moved, packed):
            self.cli("report", "verify", "--run", saved, "--require-full", "--require-coverage")
            self.assertIn("call_context", self.cli("policy", "audit", "cppcheck", "--run", saved))
        report = moved / "reports/cppcheck"
        folder = report / "artifacts" / self.primary["call_context"]["directory"]
        for path in (folder / "analysis.xml", folder / "context-1.ci"):
            original = path.read_bytes()
            path.write_bytes(original + b"\n")
            self.assertIn("checksum", self.cli("report", "verify", "--run", moved, status=2))
            path.unlink()
            self.cli("report", "verify", "--run", moved, status=2)
            path.write_bytes(original)
        key, = self.findings["declarations"]
        call, = self.findings["declarations"][key]["calls"]
        call["line"] += 1
        self.rewrite(report, "findings.json.zst", zstd.compress(json.dumps(self.findings).encode()))
        self.assertIn("decision", self.cli("report", "verify", "--run", moved, status=2))
        call["line"] -= 1
        self.rewrite(report, "findings.json.zst", zstd.compress(json.dumps(self.findings).encode()))
        self.primary["call_context"]["completed"] = []
        self.rewrite(report, "sources.json", json.dumps(self.sources).encode())
        self.assertIn("call context", self.cli("report", "verify", "--run", moved, status=2))

    @staticmethod
    def rewrite(report, name, raw):
        """Keep the outer hashes valid to exercise semantic checks."""
        (report / name).write_bytes(raw)
        run = json.loads((report / "run.json").read_bytes())
        run["evidence_sha256"][name] = hashlib.sha256(raw).hexdigest()
        (report / "run.json").write_text(json.dumps(run))
        reindex(report)
