"""Pin the public result independently of driver-specific metadata."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from jsonschema import Draft202012Validator

from osa_k.reporting.evidence import ReportSession, report_inventory
from osa_k.reporting.result import AnalysisResult, Coverage

from tests.fixtures.project import KIT


class ResultTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        schema = json.loads((KIT / "schemas/run.schema.json").read_text())
        Draft202012Validator.check_schema(schema)
        cls.validator = Draft202012Validator(schema)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))

    def publish(self, session, result):
        session.finish({"command": ["osa-k", "run", "sample"], "project": "sample",
                        "invocation_id": "a" * 32, "plan_sha256": "b" * 64}, result)
        report_inventory(session.directory)
        data = json.loads((session.directory / "run.json").read_text())
        self.validator.validate(data)
        return data

    def test_terminal_records_and_artifact_inventory(self):
        for result, outcome, status in (
            (AnalysisResult.assessed("sample", 0), "clean", 0),
            (AnalysisResult.assessed("sample", 0, skipped=True), "skipped", 0),
            (AnalysisResult.assessed("sample", 1, findings=2), "findings", 1),
            (AnalysisResult.assessed("sample", 1, findings=2, failures=["partial"]), "incomplete", 2),
            (AnalysisResult.incomplete("sample", "build failed"), "incomplete", 2),
        ):
            with self.subTest(outcome=outcome, status=status):
                session = ReportSession.create(self.root / str(len(list(self.root.iterdir()))))
                if not result.failures:
                    session.summary.write_text("Test summary\n")
                raw = session.directory / "artifacts/raw.log"
                raw.write_text("evidence")
                data = self.publish(session, result)
                self.assertEqual((data["outcome"], data["status"]), (outcome, status))
                self.assertEqual(data["findings"], result.findings)
                self.assertTrue(raw.is_file())
                inventory = json.loads((session.directory / "files.json").read_text())
                self.assertEqual({row["path"]: row["bytes"] for row in inventory},
                                 {str(p.relative_to(session.directory)): p.stat().st_size
                                  for p in session.directory.rglob("*")
                                  if p.is_file() and p.name != "files.json"})
                for change in ({"status": 7},
                               {"findings": -1}, {"outcome": None}):
                    self.assertFalse(self.validator.is_valid(data | change))

    def test_incomplete_coverage_overrides_native_success(self):
        session = ReportSession.create(self.root / "report")
        result = AnalysisResult.assessed("sample", 0, coverage=Coverage("rule", 7, 6, 2))
        data = self.publish(session, result)
        self.assertEqual(data["outcome"], "incomplete")
        self.assertEqual(data["coverage"], dict(unit="rule", selected=7, completed=6, failed=1, excluded=2))
        with self.assertRaises(ValueError):
            Coverage("file", 1, 2)

    def test_inconsistent_worker_coverage_is_rejected(self):
        session = ReportSession.create(self.root / "report")
        session.summary.write_text("PASS")
        data = AnalysisResult.assessed("sample", 0, coverage=Coverage("file", 2, 2)).record()
        data["coverage"]["failed"] = 1
        (session.directory / "driver.json").write_text(json.dumps(data))
        self.assertEqual(session.receive("sample", 0).outcome, "incomplete")

    def test_interrupt_wins_over_a_partial_success(self):
        for exit_code in (130, -2, 143, -15):
            with self.subTest(exit_code=exit_code):
                session = ReportSession.create(self.root / str(exit_code))
                session.summary.write_text("PASS")
                data = self.publish(session, session.receive("sample", exit_code))
                self.assertEqual(data["outcome"], "interrupted")
                self.assertEqual(data["status"], 128 - exit_code if exit_code < 0 else exit_code)
                self.assertNotIn("PASS", session.summary.read_text())
                self.assertTrue((session.directory / "artifacts/driver-summary.log").is_file())
