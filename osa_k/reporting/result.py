"""One terminal result for a managed check, independent of native exit codes."""

from dataclasses import asdict, dataclass, field
from enum import StrEnum
import json
from typing import NotRequired

from osa_k.policy.schema import unique_object, validate
from osa_k.runtime.timing import validate_timing


FAILURE = dict(code=str, message=str, profile=NotRequired[str], batch=NotRequired[int],
               native_status=NotRequired[int], input=NotRequired[str], log=NotRequired[str])


def validate_failures(items):
    validate(items, [FAILURE], "failures")
    if any(item.get("batch", 1) < 1 for item in items):
        raise ValueError("Invalid failure batch number")


def failure(message, code="analysis_failed", **details):
    return dict(code=code, message=message, **{k: v for k, v in details.items() if v is not None})


class Outcome(StrEnum):
    CLEAN = "clean"
    FINDINGS = "findings"
    INCOMPLETE = "incomplete"
    SKIPPED = "skipped"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class Coverage:
    """Count work in one native unit, excluding deliberate policy omissions."""

    unit: str
    selected: int
    completed: int
    excluded: int = 0

    def __post_init__(self):
        if self.unit not in {"file", "patch", "translation_unit", "rule"}:
            raise ValueError(f"Unknown coverage unit: {self.unit}")
        if not 0 <= self.completed <= self.selected or self.excluded < 0:
            raise ValueError("Invalid coverage counts")

    @property
    def failed(self):
        return self.selected - self.completed

    def record(self):
        return {**asdict(self), "failed": self.failed}


@dataclass(frozen=True)
class AnalysisResult:
    analyzer: str
    outcome: Outcome
    findings: int
    failures: tuple[dict, ...]
    driver_status: int | None
    coverage: Coverage | None = None
    timing: dict = field(default_factory=dict)

    @property
    def status(self):
        if self.outcome == Outcome.INTERRUPTED:
            return self.driver_status
        if self.outcome == Outcome.INCOMPLETE:
            return 2
        return int(self.outcome == Outcome.FINDINGS)

    @classmethod
    def assessed(cls, analyzer, status, *, findings=0, failures=(), skipped=False, coverage=None):
        """Execution and coverage failures take precedence over known findings."""
        reasons = tuple(failure(item) if isinstance(item, str) else item for item in failures)
        if findings < 0 or skipped and findings:
            raise ValueError(f"{analyzer}: inconsistent finding count")
        if coverage and coverage.failed and not reasons:
            reasons = (failure(f"{analyzer}: {coverage.failed} selected inputs did not complete", "coverage"),)
        if not reasons and status != int(bool(findings)):
            reasons = (failure(f"{analyzer} did not complete successfully (driver exit {status})", "driver_exit"),)
        if reasons:
            outcome = Outcome.INCOMPLETE
        elif skipped:
            outcome = Outcome.SKIPPED
        elif findings:
            outcome = Outcome.FINDINGS
        else:
            outcome = Outcome.CLEAN
        return cls(analyzer, outcome, findings, reasons, status, coverage)

    @classmethod
    def incomplete(cls, analyzer, reason, status=None):
        return cls(analyzer, Outcome.INCOMPLETE, 0, (failure(reason, "driver_failure", log="execution.log"),), status)

    @classmethod
    def interrupted(cls, analyzer, status):
        return cls(analyzer, Outcome.INTERRUPTED, 0, (failure("Analysis interrupted", "interrupted"),), status)

    def record(self):
        return {**asdict(self), "status": self.status, "failures": list(self.failures),
                "coverage": self.coverage.record() if self.coverage else None}

    @classmethod
    def read_worker(cls, path, tool, exit_code):
        data = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
        coverage = None
        if isinstance(data, dict) and data.get("coverage") is not None:
            counts = data["coverage"]
            validate(counts, {"unit": str, "selected": int, "completed": int,
                              "excluded": int, "failed": int}, str(path))
            coverage = Coverage(counts["unit"], counts["selected"], counts["completed"], counts["excluded"])
        validate(data, {"coverage": dict if coverage else type(None), "analyzer": str, "outcome": str, "findings": int, "failures": list,
                        "driver_status": int, "status": int, "timing": dict}, str(path))
        validate_failures(data["failures"])
        result = cls.assessed(tool, data["driver_status"], findings=data["findings"],
                              failures=data["failures"], coverage=coverage,
                              skipped=data["outcome"] == Outcome.SKIPPED)
        validate_timing(data["timing"], driver=True)
        result.timing.update(data["timing"])
        if result.record() != data or result.status != exit_code:
            raise ValueError(f"{tool}: inconsistent driver result (worker exit {exit_code})")
        return result
