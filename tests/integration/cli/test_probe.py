"""Exercise static declarations and selected dependency probes without a build."""

import json
import os
import shutil
import subprocess
import sys

from jsonschema import Draft202012Validator

from tests.fixtures.managed import ManagedProject
from tests.fixtures.project import KIT, forbid_execution
from tests.requirements import requires_checkpatch


class ProbeTest(ManagedProject):
    def setUp(self):
        super().setUp()
        self.settings = self.root / "settings"
        self.manifest = self.settings / "project.json"
        self.ops = self.settings / "project_ops.py"
        self.called = forbid_execution(self.ops)
        self.env.update(KERNEL_BUILD=str(self.root))
        self.env["PATH"] = str(self.root)
        for program in ("git", "perl"):
            target = shutil.which(program)
            if target:
                (self.root / program).symlink_to(target)
            else:
                self.executable(program, "")
        self.executable("cppcheck", "import sys; assert sys.argv[1:] == ['--version']; print('Cppcheck 2.22.0')")
        for name in ("make", "diff", "clang", "clang-tidy", "sparse", "smatch", "cc"):
            self.executable(name, "import sys; assert sys.argv[1:] == ['--version']; print('fixture 1')")
        self.env.update(COCCINELLE_DIR=str(self.root), spatch="custom-spatch", SMATCH_DATA_DIR=str(self.root))
        (self.root / "test.cocci").write_text("virtual report")
        (self.root / "kernel.unreachable.turn_off").touch()
        (self.root / "builtin.h").touch()
        self.executable("custom-spatch", f"""
            import sys
            assert sys.argv[1:] in (["--help"], ["--version"])
            print("spatch version 1.0")
            print("--macro-file-builtins file (default={self.root}/builtin.h)")
        """)

    def probe(self, *args, status=0, cwd=None):
        proc = subprocess.run([sys.executable, "-B", KIT / "osa-k", "project", "probe", "--root", self.root,
                               "--config-dir", "settings", "--format", "json", *args],
                              cwd=cwd, env=self.env, text=True, capture_output=True, timeout=30)
        self.assertFalse(self.called.exists(), "project probe ran a build operation")
        self.assertEqual(proc.returncode, status, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        Draft202012Validator(json.loads((KIT / "schemas/project-probe.schema.json").read_bytes())).validate(data)
        self.assertEqual(any(row["errors"] for row in data["analyzers"].values()), status == 2)
        return data["analyzers"]

    def test_cppcheck_version_is_checked_without_a_database(self):
        for version in ("Cppcheck 2.17.1", "Cppcheck 2.21.0", "unknown", "Cppcheck 2.22bad"):
            with self.subTest(version=version):
                self.executable("cppcheck", f"print({version!r})")
                row = self.probe("--analyzer", "cppcheck", status=2)["cppcheck"]
                error, = row["errors"]
                self.assertEqual((error["kind"], error["state"]), ("analyzer", "broken"))
                self.assertIn("Cppcheck 2.22 or newer", error["message"])
                self.assertIsNone(row["observed_sha256"])
        for version in ("Cppcheck 2.22", "Cppcheck 2.22.0", "Cppcheck 3.0.0"):
            self.executable("cppcheck", f"print({version!r})")
            self.probe("--analyzer", "cppcheck")

    def test_operation_distinguishes_absent_and_non_executable_commands(self):
        doc = json.loads(self.manifest.read_text())
        doc["ops"]["commands"]["compile_commands"]["command"][0] = "./export"
        self.manifest.write_text(json.dumps(doc))
        for state in ("missing", "broken"):
            with self.subTest(state=state):
                error, = self.probe("--analyzer", "csa", status=2)["csa"]["errors"]
                self.assertEqual((error["kind"], error["state"]), ("project_dependency", state))
                self.assertEqual(error["name"], "ProjectOps.compile_commands")
            (self.root / "export").touch()

    def test_checkpatch_needs_the_perl_json_encoder_even_when_version_works(self):
        (self.root / "perl").unlink()
        self.executable("perl", """
            import sys
            if "--version" in sys.argv:
                print("version OK")
            elif "-MJSON::PP" in sys.argv:
                sys.exit("Can't locate JSON/PP.pm")
        """)
        row = self.probe("--analyzer", "checkpatch", status=2)["checkpatch"]
        error, = row["errors"]
        self.assertEqual((error["kind"], error["state"], error["name"]),
                         ("tool_dependency", "missing", "JSON::PP"))
        self.assertIsNone(row["observed_sha256"])

        (self.root / "diff").unlink()
        row = self.probe("--analyzer", "checkpatch", status=2)["checkpatch"]
        self.assertCountEqual([(e["kind"], e["state"], e["name"]) for e in row["errors"]],
                              [("tool_dependency", "missing", name) for name in ("diff", "JSON::PP")])
        self.assertIsNone(row["observed_sha256"])

    def run_checkpatch(self, caller, run, *args, status=0):
        result = subprocess.run([sys.executable, "-B", KIT / "osa-k", "run", "checkpatch",
                                 "--root", self.root, "--config-dir", "settings", "--run-dir", run, *args],
                                env=self.env, cwd=caller, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return json.loads((run / "reports/checkpatch/run.json").read_bytes())

    @requires_checkpatch("diff")
    def test_checkpatch_uses_the_callers_perl_libraries_for_probe_and_scan(self):
        caller = self.root / "caller"
        library = caller / "perllib"
        library.mkdir(parents=True)
        (library / "CallerOnly.pm").write_text("package CallerOnly; 1;\n")
        (self.root / "src/unit.c").write_text("int value;\n")
        base = dict(self.env, HOME=str(caller), PATH=os.environ["PATH"], PERL5OPT="-MCallerOnly")
        other = self.root / "job:1"
        other.mkdir()
        for directory, paths in ((caller, dict(PERL5LIB="missing:perllib")),
                                 (caller, dict(PERLLIB="missing:perllib")),
                                 (other, dict(PERL5LIB=str(library), PERLLIB="unused"))):
            with self.subTest(paths=paths):
                self.env = dict(base, **paths)
                row = self.probe("--analyzer", "checkpatch", cwd=directory)["checkpatch"]
                self.assertIsNotNone(row["observed_sha256"])
                record = self.run_checkpatch(directory, self.root / "-".join(paths), "--require-coverage")
                self.assertEqual(record["tool"]["version"]["status"], 0)
                self.assertEqual(record["coverage"]["completed"], 1)

    def test_unrepresentable_path_only_blocks_selected_checkpatch_inputs(self):
        caller = self.root / "job:1"
        caller.mkdir()
        self.env.update(HOME=str(caller), PATH=f"bin:{self.root}")
        for file, outcome, status in (("src/vendor/ignored.c", "skipped", 0), ("src/unit.c", "incomplete", 2)):
            with self.subTest(file=file):
                record = self.run_checkpatch(caller, self.root / outcome, file, status=status)
                self.assertEqual(record["outcome"], outcome)
                self.assertIsNone(record["tool"]["version"]["status"])
                self.assertIn("relative PATH", record["tool"]["version"]["output"])
                if outcome == "incomplete":
                    self.assertIn("relative PATH", record["failures"][0]["message"])

    def test_selected_ops_without_make_or_unrelated_python(self):
        doc = json.loads(self.manifest.read_bytes())
        (self.root / "make").unlink()
        doc["ops"] = dict(commands={"kbuild_check": {"command": ["make", "{checker}"]}})
        self.manifest.write_text(json.dumps(doc))
        self.assertEqual(self.probe("--analyzer", "checkpatch")["checkpatch"]["operations"], [])
        self.assertIn("make", str(self.probe("--analyzer", "sparse", status=2)["sparse"]["errors"]))
        (self.root / "diff").unlink()
        self.probe("--analyzer", "checkpatch", status=2)

    def test_drivers_and_overrides(self):
        rows = self.probe()
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows["coccicheck"]["resources"]["rules"], 1)
        self.assertEqual(rows["sparse"]["deferred"], ["kernel_checker_validation"])
        self.assertEqual(rows["csa"]["operations"], ["compile_commands"])
        self.assertEqual(rows["cppcheck"]["deferred"], ["compilation_database"])
        self.env.update(CSA_CLANG="missing-clang", CLANG_TIDY="missing-tidy")
        (self.root / "kernel.unreachable.turn_off").unlink()
        (self.root / "test.cocci").unlink()
        (self.root / "sparse").unlink()
        (self.root / "cppcheck").unlink()
        (self.root / "perl").unlink()
        self.assertTrue(all(row["errors"] for row in self.probe(status=2).values()))

    def test_pidfd_and_spatch_availability_are_independent(self):
        del self.env["spatch"]
        self.env["PYTHONPATH"] = str(self.root)
        (self.root / "sitecustomize.py").write_text("import os\nvars(os).pop('pidfd_open', None)\n")
        row = self.probe("--analyzer", "coccicheck", status=2)["coccicheck"]
        self.assertCountEqual([(e["kind"], e["state"]) for e in row["errors"]],
                              [("analyzer", "missing"), ("resource", "invalid")])
        self.assertIn("pidfd_open", str(row["errors"]))
        self.assertIsNone(row["observed_sha256"])

    def test_relative_path_in_a_directory_containing_a_colon(self):
        caller = self.root / "work:tree"
        self.executable("work/git", "raise SystemExit('wrong Git')")
        self.executable("work:tree/bin/cppcheck", "print('Cppcheck 2.22')")
        self.env["PATH"] = f"bin:{self.root}"
        row = self.probe("--analyzer", "cppcheck", cwd=caller)["cppcheck"]
        self.assertEqual(row["executables"]["git"], str(self.root / "git"))
        self.assertEqual(row["executables"]["cppcheck"], str(caller / "bin/cppcheck"))

    def test_missing_relative_analyzer_cannot_fall_back_to_path(self):
        caller = self.root / "caller"
        caller.mkdir()
        for tool, variable, name in (("csa", "CSA_CLANG", "clang"), ("clang-tidy", "CLANG_TIDY", "clang-tidy"),
                                     ("coccicheck", "spatch", "spatch")):
            with self.subTest(tool=tool):
                self.executable(name, "from pathlib import Path\nPath(__file__).with_suffix('.called').touch()")
                override = "./" + name
                self.env[variable] = override
                args = [] if tool == "coccicheck" else ["--compile-commands", self.database]
                row = self.probe("--analyzer", tool, *args, cwd=caller, status=2)[tool]
                self.assertIn(("analyzer", "broken"), [(e["kind"], e["state"]) for e in row["errors"]])
                run = self.root / f"run-{tool}"
                result = subprocess.run([sys.executable, "-B", KIT / "osa-k", "run", tool, "--root", self.root,
                                         "--config-dir", "settings", "--run-dir", run, *args],
                                        cwd=caller, env=self.env, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                directory = run / "reports" / tool
                record = json.loads((directory / "run.json").read_bytes())
                self.assertEqual(record["outcome"], "incomplete")
                self.assertIn(override, record["failures"][0]["message"])
                self.assertIsNone(record["tool"]["binary"])
                self.assertIsNone(record["driver_status"])
                self.assertFalse((directory / "request.json").exists())
                self.assertFalse((self.root / (name + ".called")).exists())

    def test_out_of_scope_input_does_not_require_a_kbuild_checker(self):
        source = "userspace/reader/skip.c"
        (self.root / source).touch()
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                (self.root / tool).unlink()
                self.assertIn("Outcome: skipped", self.invoke(tool, source))
                self.assertIn("Outcome: incomplete", self.invoke(tool, "src/unit.c", status=2))

    def test_relative_spatch_is_resolved_before_entering_the_project(self):
        caller = self.root / "caller"
        caller.mkdir()
        self.executable("caller/spatch", """
            import shlex, sys
            if "--version" in sys.argv:
                print("spatch version 1.2")
            elif "--help" in sys.argv:
                print("--macro-file-builtins file (default=builtin.h)")
            elif "--print-options-only" in sys.argv:
                print("options:", shlex.join(sys.argv))
            else:
                assert "--file-groups" in sys.argv
                print("OSA_K_COCCI_STARTED")
                print("HANDLING: src/unit.c")
                print("OSA_K_COCCI_COMPLETE")
        """)
        (self.root / "test.cocci").write_text("virtual report\n@@\n@@\n...\n")
        self.env.update(spatch="./spatch")
        row = self.probe("--analyzer", "coccicheck", "--rule", "test.cocci", cwd=caller)["coccicheck"]
        binary = str(caller / "spatch")
        self.assertEqual(row["executables"]["./spatch"], binary)
        self.assertEqual(row["resources"]["builtins"], [str(self.root / "builtin.h")])
        self.assertTrue(row["observed_sha256"])
        run = self.root / "reports"
        result = subprocess.run([sys.executable, "-B", KIT / "osa-k", "run", "coccicheck", "--rule", "test.cocci",
                                 "--root", self.root, "--config-dir", "settings", "--run-dir", run, "--jobs", "1"],
                                cwd=caller, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads((run / "reports/coccicheck/run.json").read_bytes())
        self.assertEqual(record["tool"]["binary"], binary)
        self.assertEqual(record["coverage"]["completed"], 1)

    def test_coccinelle_resolves_rules_and_effective_builtins_from_project_root(self):
        rules = self.root / "rules"
        rules.mkdir()
        (rules / "one.cocci").write_text("// Options: --macro-file-builtins rules/local.h\nvirtual report")
        (rules / "two.cocci").write_text("// Options: --macro-file-builtins=rules/other.h\nvirtual report")
        local = rules / "local.h"
        local.touch()
        self.env.update(cocci="rules/one.cocci", COCCINELLE_DIR="rules")
        args = ("--analyzer", "coccicheck")
        info = self.probe(*args, "--rule", "rules/one.cocci")["coccicheck"]["resources"]
        self.assertEqual(info, {"rules": 1, "builtins": [str(local)]})
        error, = self.probe(*args, status=2)["coccicheck"]["errors"]
        self.assertEqual((error["kind"], error["state"]), ("resource", "invalid"))
        self.assertIn("other.h", error["name"])
        other = rules / "other.h"
        other.touch()
        self.assertEqual(self.probe(*args)["coccicheck"]["resources"]["builtins"], [str(local), str(other)])
        other.unlink()
        self.env["SPflags"] = "--macro-file-builtins builtin.h"
        info = self.probe(*args)["coccicheck"]["resources"]
        self.assertEqual(info, {"rules": 2, "builtins": [str(self.root / "builtin.h")]})

    def test_iterator_catalog_accepts_dot_prefix_and_rejects_duplicate_paths(self):
        project = json.loads(self.manifest.read_bytes())
        del project["ops"]
        self.manifest.write_text(json.dumps(project))
        self.executable("cpp", "raise SystemExit('unexpected preprocessor execution')")
        (self.root / "src/loops.h").write_text("#define WALK(i) for (; i; --i)\n")
        catalog = self.settings / "coccicheck/iterators.json"
        entries = {"./src/loops.h": ["WALK"]}
        catalog.write_text(json.dumps(entries))

        def digest():
            return self.probe("--analyzer", "coccicheck")["coccicheck"]["observed_sha256"]

        original = digest()
        self.executable("cpp", "raise SystemExit('changed preprocessor')")
        changed = digest()
        self.assertNotEqual(original, changed)
        (self.root / "src/loops.h").write_text("#define WALK(i) for (; i; i -= 2)\n")
        self.assertNotEqual(changed, digest())

        entries["src/loops.h"] = ["WALK"]
        catalog.write_text(json.dumps(entries))
        errors = self.probe("--analyzer", "coccicheck", status=2)["coccicheck"]["errors"]
        self.assertIn("duplicate policy key: src/loops.h", str(errors))

    def test_malformed_iterator_catalog_does_not_abort_other_probes(self):
        catalog = self.settings / "coccicheck/iterators.json"
        for value in ([], {"src/unit.c": "name"}, {"src/unit.c": [1]}):
            with self.subTest(value=value):
                catalog.write_text(json.dumps(value))
                rows = self.probe("--analyzer", "coccicheck", "--analyzer", "checkpatch", status=2)
                self.assertIn(str(catalog), str(rows["coccicheck"]["errors"]))
                self.assertEqual(rows["checkpatch"]["errors"], [])

    def test_smatch_data_waits_for_the_project_environment(self):
        self.env["SMATCH_DATA_DIR"] = str(self.root / "missing")
        args = ("--analyzer", "smatch")
        self.assertIn("SMATCH_DATA_DIR", str(self.probe(*args, status=2)["smatch"]["errors"]))
        doc = json.loads(self.manifest.read_bytes())
        doc["requirements"] = [dict(analyzers=["smatch"], executable="vendor-cc")]
        doc["ops"]["commands"]["build_context"] = {"command": [sys.executable, str(self.ops)]}
        self.manifest.write_text(json.dumps(doc))
        row = self.probe(*args)["smatch"]
        self.assertIn("executable/vendor-cc", row["deferred"])
        self.assertIn("smatch_data", row["deferred"])
        self.assertNotIn("smatch_data", row["resources"])
        (self.root / "smatch").unlink()
        self.assertIn("smatch", str(self.probe(*args, status=2)["smatch"]["errors"]))

    def test_rule_version_helper_participates_only_when_used(self):
        def digest():
            return self.probe("--analyzer", "coccicheck")["coccicheck"]["observed_sha256"]

        self.executable("sort", "raise SystemExit(0)")
        before = digest()
        self.executable("sort", "pass")
        self.assertEqual(before, digest())
        (self.root / "test.cocci").write_text("// Requires: 1.0\nvirtual report")
        before = digest()
        self.executable("sort", "print('version comparison passed')")
        self.assertNotEqual(before, digest())

    def test_external_database_never_loads_build_code(self):
        args = ["--compile-commands", self.database, "--analyzer", "cppcheck", "--analyzer", "csa"]
        rows = self.probe(*args)
        self.assertEqual(rows["cppcheck"]["resources"]["compilers"], [str(self.root / "cc")])
        self.assertTrue(all(not row["operations"] and not row["deferred"] for row in rows.values()))
        (self.root / "cc").unlink()
        rows = self.probe(*args, status=2)
        self.assertFalse(rows["csa"]["errors"])
        error, = rows["cppcheck"]["errors"]
        self.assertEqual((error["kind"], error["state"], error["name"]), ("tool_dependency", "missing", "cc"))

        (self.root / "cppcheck").unlink()
        errors = self.probe(*args, status=2)["cppcheck"]["errors"]
        self.assertEqual({(e["kind"], e["state"], e["name"]) for e in errors},
                         {("tool_dependency", "missing", "cc"), ("analyzer", "missing", "cppcheck")})

    def test_header_timeout_retains_selected_clang_actions(self):
        from unittest.mock import patch
        from osa_k.analyzers.clang_common import lifecycle
        from osa_k.compilation.request import Compilation
        from osa_k.execution.context import AnalysisContext
        from osa_k.execution.selection import Selection
        from osa_k.project import discover
        from osa_k.reporting.reports import Reports

        project = discover(self.root, config_dir="settings")
        for tool in ("csa", "clang-tidy"):
            reports = Reports(self.logs, self.logs / "summary.log")
            ctx = AnalysisContext.create(project, tool, reports=reports,
                                         compilation=Compilation({"all": "all"}, str(self.database), origin="supplied"))
            with patch("osa_k.integration.requirements.headers", side_effect=subprocess.TimeoutExpired("cc", 15)):
                result = lifecycle.run(ctx, Selection(), label=tool, prepare=lambda *_: (None, None),
                                       finish=None, summary=lambda *_: "timeout")
            self.assertEqual(result.status, 2)
            self.assertIn("timed out", result.failures[0]["message"])
            self.assertEqual((result.coverage.selected, result.coverage.completed), (1, 0))
            self.assertEqual(ctx.sources.selected, {"src/unit.c"})
            self.assertEqual(ctx.sources.completed, set())
            manifest, = (self.logs / tool).glob(f"*/{tool}.json")
            self.assertEqual(json.loads(manifest.read_bytes())["state"], "incomplete")

    def test_unusable_header_compiler_is_not_a_bad_resource(self):
        doc = json.loads(self.manifest.read_bytes())
        doc["requirements"] = [dict(analyzers=["csa"], targets=["driver"], header="vendor.h")]
        self.manifest.write_text(json.dumps(doc))
        (self.root / "cc").chmod(0o644)
        row = self.probe("--analyzer", "csa", "--compile-commands", self.database, status=2)["csa"]
        error, = row["errors"]
        self.assertEqual((error["kind"], error["state"], error["name"]), ("tool_dependency", "broken", "cc"))

    def test_compiler_and_analyzer_with_the_same_spelling_have_distinct_roles(self):
        doc = json.loads(self.manifest.read_bytes())
        doc["requirements"] = [dict(analyzers=["csa"], targets=["driver"], header="vendor.h")]
        self.manifest.write_text(json.dumps(doc))
        caller = self.root / "caller"
        caller.mkdir()
        self.executable("caller/clang", "import sys; assert sys.argv[1:] == ['--version']; print('fixture 1')")
        self.env["CSA_CLANG"] = "./clang"
        entry, = json.loads(self.database.read_bytes())
        entry["directory"] = str(self.root / "src")
        entry["arguments"][0] = "./clang"
        self.database.write_text(json.dumps([entry]))
        args = ("--analyzer", "csa", "--compile-commands", self.database)
        for state in ("missing", "broken"):
            row = self.probe(*args, cwd=caller, status=2)["csa"]
            self.assertEqual(row["executables"]["./clang"], str(caller / "clang"))
            error, = row["errors"]
            self.assertEqual((error["kind"], error["state"], error["name"]), ("tool_dependency", state, "./clang"))
            (self.root / "src/clang").touch()

    def test_selected_executables_and_project_failures_have_distinct_owners(self):
        args = ("--analyzer", "checkpatch")
        row = self.probe(*args)["checkpatch"]
        digest = row["observed_sha256"]
        self.assertEqual(len(digest), 64)
        self.assertEqual(self.probe(*args)["checkpatch"]["observed_sha256"], digest)
        (self.root / "spelling.txt").write_text("new dictionary")
        self.assertEqual(self.probe(*args)["checkpatch"]["observed_sha256"], digest)

        doc = json.loads(self.manifest.read_bytes())
        doc["requirements"] = [dict(analyzers=["checkpatch"], executable="project-compiler")]
        self.manifest.write_text(json.dumps(doc))
        error, = self.probe(*args, status=2)["checkpatch"]["errors"]
        self.assertEqual((error["kind"], error["state"]), ("project_dependency", "missing"))
        (self.root / "project-compiler").touch()
        error, = self.probe(*args, status=2)["checkpatch"]["errors"]
        self.assertEqual((error["kind"], error["state"]), ("project_dependency", "broken"))
        self.probe("--analyzer", "cppcheck")
        self.executable("project-compiler", "raise SystemExit('must not run')")
        (self.root / "perl").unlink()
        self.executable("perl", "import sys; sys.exit(0 if sys.argv[1:] == ['--version'] else 4)")
        row = self.probe(*args, status=2)["checkpatch"]
        self.assertCountEqual([(e["kind"], e["state"], e["name"]) for e in row["errors"]],
                              [("analyzer", "broken", "checkpatch"), ("tool_dependency", "missing", "JSON::PP")])
        (self.root / "perl").unlink()
        error, = self.probe(*args, status=2)["checkpatch"]["errors"]
        self.assertEqual((error["kind"], error["state"]), ("tool_dependency", "missing"))
        self.executable("perl", "raise SystemExit(4)")
        error, = self.probe(*args, status=2)["checkpatch"]["errors"]
        self.assertEqual((error["kind"], error["state"]), ("tool_dependency", "broken"))
        (self.root / "cppcheck").unlink()
        error, = self.probe("--analyzer", "cppcheck", status=2)["cppcheck"]["errors"]
        self.assertEqual((error["kind"], error["state"]), ("analyzer", "missing"))

    def test_discovery_without_git_reports_a_tool_error(self):
        git = self.root / "git"
        git.unlink()
        for state in ("missing", "broken"):
            result = subprocess.run([sys.executable, "-B", KIT / "osa-k", "project", "probe",
                                     "--root", self.root, "--config-dir", "settings", "--format", "json"],
                                    capture_output=True, env=self.env, timeout=30)
            self.assertEqual(result.returncode, 2)
            error, = json.loads(result.stdout)["errors"]
            self.assertEqual((error["kind"], error["state"], error["name"]), ("tool_dependency", state, "git"))
            git.touch()

    def test_invalid_project_has_a_machine_readable_error(self):
        self.manifest.write_text("{}")
        result = subprocess.run([sys.executable, "-B", KIT / "osa-k", "project", "probe",
                                 "--root", self.root, "--config-dir", "settings", "--format", "json"],
                                capture_output=True, env=self.env, timeout=30)
        self.assertEqual(result.returncode, 2)
        error, = json.loads(result.stdout)["errors"]
        self.assertEqual((error["kind"], error["state"]), ("configuration", "invalid"))
