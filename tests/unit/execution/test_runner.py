"""Check report publication independently of installed analyzers and Kbuild."""

import contextlib
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from osa_k.execution.selection import Selection
from osa_k.reporting import evidence, metadata
from osa_k.execution import plan, runner
from osa_k.runtime import process
from osa_k.compilation.request import Compilation
from osa_k.project import discover
from tests.fixtures.project import KIT, copy_config
from osa_k.reporting.invocation import Invocation


class EntrypointTest(unittest.TestCase):
    def test_interrupt_restores_the_handler_and_preserves_arguments(self):
        previous = signal.getsignal(signal.SIGTERM)
        args = ["checker", "--verbose", "file.c"]

        def interrupt():
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

        with patch.object(sys, "argv", args.copy()):
            self.assertEqual(process.entrypoint(interrupt), 128 + signal.SIGTERM)
            self.assertEqual(sys.argv, args)
        self.assertIs(signal.getsignal(signal.SIGTERM), previous)


class ProgressTest(unittest.TestCase):
    def test_deadline_still_applies_across_progress_updates(self):
        command = ["tool"]
        with (patch.object(process, "time") as clock,
              patch.object(process, "start") as start,
              patch.object(process, "stop") as stop,
              patch.object(sys, "stderr", io.StringIO()) as output,
              self.assertRaises(subprocess.TimeoutExpired) as failure):
            clock.monotonic.return_value = 0
            child = start.return_value.__enter__.return_value

            def wait(data, *, timeout):
                clock.monotonic.return_value += timeout
                raise subprocess.TimeoutExpired(command, timeout)

            child.communicate.side_effect = wait
            process.run(command, timeout=45, progress="test")
        self.assertIn("test: running", output.getvalue())
        self.assertEqual(clock.monotonic.return_value, 45)
        self.assertEqual(failure.exception.timeout, 45)
        stop.assert_called_once_with(child, timeout=2)

    def test_terminal_progress_can_be_rendered_and_cleared(self):
        with patch.dict(os.environ, TERM="xterm"), patch("sys.stderr") as terminal:
            terminal.isatty.return_value = True
            progress = process.Progress("compiler")
            progress.update()
            self.assertTrue(progress.visible)
            progress.finish(0)
            output = "".join(call.args[0] for call in terminal.write.call_args_list)
            self.assertIn("compiler", output)
            self.assertIn("\r\033[2K", output)
            self.assertIn("exit 0", output)


class ReportFilesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="osa-k-report-files-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / ".osa-k"
        self.cache.mkdir(parents=True)
        self.destination = self.root / "published"

    def test_excerpt_retains_failure_tail_without_dumping_build_progress(self):
        log = self.cache / "execution.log"
        log.write_text("CC unit.c\n" * 100 + "fatal error: missing header\n")
        excerpt = evidence.failure_excerpt(log)
        self.assertEqual(len(excerpt.splitlines()), 24)
        self.assertTrue(excerpt.endswith("fatal error: missing header"))

    def test_inventory_prints_existing_paths_with_spaces(self):
        nested = self.destination / "artifacts/worker evidence"
        nested.mkdir(parents=True)
        (nested / "findings.json.zst").write_text("{}\n")
        (self.destination / "summary.log").write_text("FAIL\n")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            evidence.report_inventory(self.destination)
        text = output.getvalue()
        paths = {line.strip() for line in text.splitlines()}
        for path in (self.destination / "summary.log", nested / "findings.json.zst", self.destination / "files.json"):
            self.assertIn(str(path), paths)
            self.assertTrue(path.is_file())
        self.assertNotIn("rules.json", text)


class ToolIdentityTest(unittest.TestCase):
    def test_compiler_search_keeps_directory_boundaries_and_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build = root / "build:target"
            for folder in (root / "build", build / "bin"):
                folder.mkdir(parents=True)
                (folder / "cc").symlink_to(sys.executable)
            env = {"PATH": ":bin"}
            self.assertEqual(process.required_tool("cc", directory=build, env=env), str(build / "bin/cc"))
            (build / "cc").touch()
            self.assertEqual(process.required_tool("cc", directory=build, env=env), str(build / "bin/cc"))
            with self.assertRaises(process.ToolError) as error:
                process.required_tool("./cc", directory=build, env=env)
            self.assertEqual(error.exception.state, "broken")
            (build / "cc").chmod(0o755)
            self.assertEqual(process.required_tool("cc", directory=build, env=env), str(build / "cc"))

    def test_metadata_uses_the_supplied_environment_before_changing_directory(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            Path("bin").mkdir()
            Path("bin/perl").symlink_to(sys.executable)
            Path("checkpatch.pl").write_text("print('version from fixture')")
            env = {"CHECKPATCH_PATH": directory, "PATH": "bin"}
            info = metadata.tool_info("checkpatch", env)
            self.assertEqual(info["version"]["output"], "version from fixture")
            Path("bin/checkpatch-helper").symlink_to(sys.executable)
            with patch.dict(os.environ, PATH="bin"):
                self.assertIsNone(process.executable_path("checkpatch-helper", {}))

    def test_coccinelle_metadata_uses_the_overridden_binary(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "custom-spatch"
            executable.write_text("custom executable")
            executable.chmod(0o755)
            with patch.dict(os.environ, spatch=str(executable)), \
                    patch.object(metadata, "probe", return_value={"status": 0, "output": "v-test"}):
                info = metadata.tool_info("coccicheck")
            self.assertEqual(info["binary"], str(executable))
            self.assertEqual(info["sha256"], hashlib.sha256(executable.read_bytes()).hexdigest())

    def test_checkpatch_metadata_resolves_the_same_script_as_the_driver(self):
        with patch.dict(os.environ, TARGET_KERNEL_RELEASE="fixture-target", clear=True), \
                patch.object(metadata, "probe", return_value={"status": 0, "output": "Version: 1"}):
            expected = "/lib/modules/fixture-target/build/scripts/checkpatch.pl"
            self.assertEqual(metadata.tool_info("checkpatch")["binary"], expected)
            os.environ["KERNEL_BUILD"] = "/probe"
            self.assertEqual(metadata.tool_info("checkpatch")["binary"],
                             "/probe/scripts/checkpatch.pl")
            with patch.dict(os.environ, CHECKPATCH_PATH="/custom/scripts"):
                self.assertEqual(metadata.tool_info("checkpatch")["binary"],
                                 "/custom/scripts/checkpatch.pl")

    def test_checkpatch_report_identifies_the_complete_downloaded_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = ("scripts/checkpatch.pl", "scripts/spelling.txt",
                     "scripts/const_structs.checkpatch", "scripts/type_macros.checkpatch",
                     "Documentation/dev-tools/checkpatch.rst")
            for name in files:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name)
            source = "Repository: fixture\nCommit: " + "1" * 40 + "\n"
            (root / "scripts/checkpatch-source.txt").write_text(source)
            with patch.dict(os.environ, CHECKPATCH_PATH=str(root / "scripts")), \
                    patch.object(metadata, "probe", return_value={"status": 0, "output": "v1"}):
                info = metadata.tool_info("checkpatch")
            self.assertEqual(info["source"], source)
            self.assertEqual(info["data_sha256"], {
                Path(name).name: hashlib.sha256(name.encode()).hexdigest() for name in files[1:]})

    def test_clang_tidy_banner_is_not_reported_as_a_version(self):
        tool = {"version": {"status": 0, "output": "LLVM (http://llvm.org/):\n"
                            "  LLVM version 22.1.8\n  Optimized build.\n"}}
        self.assertEqual(metadata.version_text(tool, "clang-tidy"), "LLVM version 22.1.8")
        tool["version"]["output"] = "LLVM (http://llvm.org/):\n"
        self.assertIn("unavailable", metadata.version_text(tool, "clang-tidy"))

    def test_checkpatch_help_is_not_reported_as_a_version(self):
        tool = {"version": {"status": 0,
                            "output": "Usage: checkpatch.pl [OPTION]...\nVersion: 0.32\n"}}
        self.assertEqual(metadata.version_text(tool, "checkpatch"), "0.32")
        tool["version"]["output"] = "Usage: checkpatch.pl [OPTION]..."
        self.assertIn("unavailable", metadata.version_text(tool, "checkpatch"))
        tool["version"] = {"status": 1, "output": "fatal: missing interpreter"}
        self.assertIn("unavailable", metadata.version_text(tool, "checkpatch"))
        self.assertIn("unavailable", metadata.version_text(tool, "smatch"))

class RunReportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="osa-k-report-run-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / ".osa-k"
        script = self.root / "fixture_worker.py"
        script.write_text(f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(KIT)!r})\n" + """
import json, os, sys
from pathlib import Path
session = Path(sys.argv[1]).parent
log = session / 'artifacts/sparse.log'
log.write_text('raw checker diagnostic\\n')
print('raw build progress; do not duplicate in console')
if os.environ.get('OMIT_SUMMARY') != '1':
    (session / "summary.log").write_text('Authoritative sparse report\\n')
status = int(os.environ['FIXTURE_STATUS'])
from tests.fixtures.managed import sparse_evidence
exit_code = sparse_evidence(session, status)
if os.getenv("INVALID_RESULT"):
    (session / "driver.json").write_text("{}")
if os.getenv("DROP_FINDINGS"):
    (session / "findings.json.zst").unlink()
sys.exit(exit_code)
""")
        script.chmod(0o755)
        self.enterContext(patch.object(runner, "worker_command", side_effect=lambda kind, path: [str(script), str(path)]))
        self.enterContext(patch.object(runner, "metadata", return_value={
            "analyzer": "sparse", "project": "sample", "tool": {"binary": "/opt/sparse"}}))
        copy_config(self.root)
        self.project = discover(self.root)
        self.enterContext(patch.object(runner, "print_metadata"))
        self.enterContext(patch.dict(os.environ, OMIT_SUMMARY="0"))

    def execute(self, status, *, audit=False):
        output = io.StringIO()
        with patch.dict(os.environ, FIXTURE_STATUS=str(status)), contextlib.redirect_stdout(output):
            actual = runner.execute(self.root, self.project, plan.CheckPlan.prepare(self.project, "sparse", Selection()),
                                    invocation=Invocation.create(self.project, ("sparse",)), jobs=2, audit=audit)
        return actual, output.getvalue()

    def test_project_program_uses_the_worker_path_in_both_directions(self):
        manifest = self.root / "scripts/analyzers/project.json"
        config = json.loads(manifest.read_bytes())
        config["requirements"] = [dict(analyzers=["sparse"], executable="vendor-cc")]
        config["ops"]["commands"]["build_context"] = {"command": [sys.executable, "context.py"]}
        manifest.write_text(json.dumps(config))
        program = self.root / "vendor-cc"
        program.touch(mode=0o755)
        original = os.environ["PATH"]
        sdk = str(self.root) + os.pathsep + original
        for parent, worker, status in ((original, sdk, 0), (sdk, original, 2)):
            payload = json.dumps(dict(environment={"PATH": worker}, metadata={}))
            (self.root / "context.py").write_text(f"print({payload!r})")
            with patch.dict(os.environ, PATH=parent, FIXTURE_STATUS="0"):
                _, self.project = runner.build_context(discover(self.root), 2)
                actual, output = self.execute(0)
                self.assertEqual(actual, status, output)
                if status:
                    self.assertIn("vendor-cc", output)
                else:
                    path, = self.cache.glob("reports/run-*/reports/sparse/run.json")
                    self.assertEqual(json.loads(path.read_bytes())["project_executables"]["vendor-cc"], str(program))

    def test_cancellation_during_finalization_omits_pending_record(self):
        from jsonschema import Draft202012Validator
        from osa_k.reporting.invocation import read_invocation

        with patch.dict(os.environ, FIXTURE_STATUS="0"), contextlib.redirect_stdout(io.StringIO()), \
                patch.object(evidence, "evidence_hashes", side_effect=process.Interrupted(signal.SIGTERM)):
            invocation = Invocation.create(self.project, ("sparse",))
            checks = plan.RunPlan.prepare(self.project, invocation.analyzers, Selection(), None)
            status = runner.run_invocation(invocation, self.project, checks, jobs=2)
        self.assertEqual(status, 143)
        pending = json.loads((invocation.report("sparse") / "run.json").read_bytes())
        self.assertIsNone(pending["outcome"])
        index = json.loads((invocation.directory / "result.json").read_bytes())
        schema = KIT / "schemas/result.schema.json"
        Draft202012Validator(json.loads(schema.read_bytes())).validate(index)
        self.assertEqual(index["status"], 143)
        self.assertEqual(index["reports"], [])
        with self.assertRaisesRegex(ValueError, "Interrupted invocation"):
            read_invocation(invocation.directory)

    def test_optional_audit_failure_cannot_change_a_finding_verdict(self):
        with patch.object(evidence, "audit_snapshot", side_effect=ValueError("test audit failure")), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            actual, _ = self.execute(1, audit=True)
        self.assertEqual(actual, 1)
        self.assertIn("test audit failure", errors.getvalue())

    def test_unrelated_checks_do_not_inherit_a_worker_database_selection(self):
        check = plan.CheckPlan.prepare(self.project, "sparse", Selection())
        self.assertEqual(check.inputs(Path("/other.json")), Compilation({}))

    def test_failure_and_success_publish_raw_evidence_without_console_dump(self):
        for status in (0, 1, 2, 7):
            actual, output = self.execute(status)
            self.assertEqual(actual, min(status, 2))
            self.assertEqual(output.count("Authoritative sparse report"), 1)
            self.assertNotIn("raw build progress", output)
            positions = [output.index(f"{phase} | sparse")
                         for phase in ("Start", "Run", "Result", "Reports")]
            self.assertEqual(positions, sorted(positions))
            self.assertIn(str(self.cache / "reports"), output)
            self.assertIn("/reports/sparse/summary.log", output)
        reports = list((self.cache / "reports").glob("run-*/reports/sparse/run.json"))
        self.assertEqual(len(reports), 4)
        self.assertEqual({json.loads(path.read_text())["driver_status"] for path in reports}, {0, 1, 2, 7})
        for path in reports:
            self.assertIn("raw build progress", (path.parent / "execution.log").read_text())
            self.assertEqual((path.parent / "artifacts/sparse.log").read_text(),
                             "raw checker diagnostic\n")
            inventory = json.loads((path.parent / "files.json").read_text())
            retained = {row["path"]: row["bytes"] for row in inventory}
            self.assertEqual(retained["artifacts/sparse.log"], len(b"raw checker diagnostic\n"))
            self.assertIn("execution.log", retained)

    def test_clean_worker_without_findings_is_incomplete(self):
        with patch.dict(os.environ, DROP_FINDINGS="1"):
            actual, output = self.execute(0)
        self.assertEqual(actual, 2)
        self.assertIn("findings.json", output)
        self.assertNotIn("Authoritative sparse report", output)

    def test_missing_result_cannot_reuse_an_old_summary(self):
        self.cache.mkdir(parents=True)
        (self.cache / "sparse.summary.log").write_text("stale success")
        with patch.dict(os.environ, OMIT_SUMMARY="1"):
            actual, output = self.execute(0)
        self.assertEqual(actual, 2)
        self.assertIn("INCOMPLETE", output)
        self.assertNotIn("stale success", output)
        report, = (self.cache / "reports").glob("run-*/reports/sparse/run.json")
        self.assertEqual(json.loads(report.read_text())["outcome"], "incomplete")

    def test_successful_exit_cannot_hide_a_malformed_result(self):
        with patch.dict(os.environ, INVALID_RESULT="1"):
            actual, output = self.execute(0)
        self.assertEqual(actual, 2)
        self.assertIn("INCOMPLETE", output)
        self.assertNotIn("Authoritative sparse report", output)
        report, = (self.cache / "reports").glob("run-*/reports/sparse/run.json")
        data = json.loads(report.read_text())
        self.assertEqual(data["outcome"], "incomplete")
        self.assertTrue((report.parent / "artifacts/driver-summary.log").is_file())


if __name__ == "__main__":
    unittest.main()
