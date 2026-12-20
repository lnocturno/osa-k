"""Contract checks for both kinds of internal subprocess."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from osa_k.execution.selection import Selection
from osa_k.execution import worker
from osa_k.execution.context import AnalysisContext
from osa_k.execution.plan import CheckPlan
from osa_k.project import discover
from tests.fixtures.project import copy_config


class WorkerTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="kit worker ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.config = copy_config(self.root, Path("custom"))
        self.project = discover(self.root, config_dir=self.config)
        self.path = self.root / "request.json"
        self.check = CheckPlan.prepare(self.project, "csa", Selection(), self.root / "compile_commands.json",
                                       self.root / "export.json")
        worker.write_driver(self.path, self.project, self.check, 2, self.check.inputs(), "/opt/clang")
        self.args = ["--request", str(self.path)]

    def test_driver_roundtrip(self):
        with patch.object(worker, "execute_driver") as execute:
            worker.dispatch("_driver", self.args)
        execute.assert_called_once_with(
            self.project, "csa", Selection(), directory=self.root, jobs=2, binary="/opt/clang",
            compilation=self.check.inputs(),
            expected=self.check.resolved.fingerprint(self.check.hashes))

    def test_changed_file_destination_stops_the_worker(self):
        link = self.root / "src/link.c"
        link.symlink_to("original.c")
        check = CheckPlan.prepare(self.project, "checkpatch", Selection("files", ("src/link.c",)))
        worker.write_driver(self.path, self.project, check, 1, check.inputs(), "/opt/checkpatch.pl")
        for target in ("replacement.c", "../../outside.c"):
            link.unlink()
            link.symlink_to(target)
            with self.subTest(target=target), patch.object(worker, "execute_driver") as execute:
                with self.assertRaisesRegex(ValueError, "changed after planning|outside the project"):
                    worker.dispatch("_driver", self.args)
                execute.assert_not_called()

    def test_worker_must_use_the_planned_directory_exclusions(self):
        with patch.dict("os.environ", INCLUDE_VENDOR="0", SAMPLE_EXCLUDE_DIRS=""):
            check = CheckPlan.prepare(self.project, "coccicheck", Selection())
            digest = check.resolved.fingerprint(check.hashes)
            for change in (dict(INCLUDE_VENDOR="1"), dict(SAMPLE_EXCLUDE_DIRS="src/extra")):
                with self.subTest(change=change), patch.dict("os.environ", change):
                    self.assertEqual(check.resolved.fingerprint(check.hashes), digest)
                    with self.assertRaisesRegex(ValueError, "changed after planning"):
                        AnalysisContext.create(self.project, "coccicheck", expected=digest)

    def test_reject_invalid_requests_before_execution(self):
        data = json.loads(self.path.read_text())
        self.path.write_text(json.dumps({key: value for key, value in data.items() if key != "binary"}))
        with self.assertRaises(ValueError):
            worker.read_request(self.path, "_driver")
        for fields in (dict(version=worker.REQUEST_VERSION + 1), dict(version=True),
                       dict(kind="_check"), dict(root="relative"),
                       dict(analyzer="all"), dict(jobs=True), dict(jobs=0), dict(lock_fd=2),
                       dict(unknown=1), dict(arguments="--verbose"),
                       dict(binary="clang"), dict(analyzer="cppcheck", binary="bin/cppcheck"),
                       dict(compilation=dict(paths={"all": "relative"}, shared=None))):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.path.write_text(json.dumps({**data, **fields}))
                worker.dispatch("_driver", self.args)

    def test_checker_requires_an_absolute_binary(self):
        ctx = AnalysisContext.create(self.project, "sparse", binary="/opt/sparse")
        path = Path(worker.checker_command(ctx, self.root)[-1])
        request = worker.read_request(path, "_check")
        self.assertEqual(request.pop("binary"), "/opt/sparse")
        for data in (request, dict(request, binary="sparse")):
            with self.subTest(data=data), self.assertRaises(ValueError):
                path.write_text(json.dumps(data))
                worker.read_request(path, "_check")

    def test_checker_does_not_load_unrelated_policies_or_report_writers(self):
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                ctx = AnalysisContext.create(self.project, tool, binary="/bin/true")
                command = worker.checker_command(ctx, self.root, probe=True)
                # Trace a fresh interpreter, independent of imports in the test runner.
                trace = subprocess.run([*command[:2], "-X", "importtime", *command[2:], "input.c"],
                                       check=True, capture_output=True, text=True)
                self.assertIn("osa_k.analyzers.sparse_smatch.exceptions", trace.stderr)
                for module in ("checkpatch.sources", "clang_common.compilation", "cppcheck.policy",
                               "coccicheck.policy", "clang_tidy.policy", "csa.policy"):
                    self.assertNotIn(f"osa_k.analyzers.{module}", trace.stderr)
                self.assertNotIn("osa_k.reporting.findings", trace.stderr)

    def test_checker_verifies_configuration_before_native_command(self):
        ctx = AnalysisContext.create(self.project, "sparse", jobs=3, binary="/opt/sparse")
        command = worker.checker_command(ctx, self.root, probe=True)
        args = command[4:] + ["--verbose", "-DTEST", "input.c"]
        request = worker.read_request(Path(command[-1]), "_check")
        self.assertTrue(request["probe"])
        self.assertEqual(request["jobs"], 3)
        policy = json.loads(ctx.policy.path.read_text())
        ctx.policy.path.write_text(json.dumps(dict(policy, coverage="Changed after planning.")))
        with self.assertRaisesRegex(ValueError, "changed after planning"):
            worker.dispatch("_check", args)

    def test_checker_cannot_adopt_a_model_modified_after_driver_start(self):
        path = self.config / "smatch/config.json"
        model = self.root / "kernel.unreachable.turn_off"
        model.write_text("before\n")
        data = json.loads(path.read_text())
        data["models"] = [{"path": model.name, "reason": "Fixture."}]
        path.write_text(json.dumps(data))
        ctx = AnalysisContext.create(self.project, "smatch", binary="/opt/smatch")
        model.write_text("after\n")
        for probe in (False, True):
            command = worker.checker_command(ctx, self.root, probe=probe)
            with self.assertRaisesRegex(ValueError, "changed after planning"):
                worker.dispatch("_check", command[4:] + ["input.c"])
