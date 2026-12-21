"""Combine validated profile records before producing any reports."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from osa_k.reporting.result import AnalysisResult, failure


@dataclass(frozen=True)
class Totals:
    findings: Counter
    identifiers: Counter
    advisory: Counter
    reasons: dict


def profile_failures(runs):
    for row in runs:
        for reason in row.get("failures", []):
            issue = failure(reason, "preparation") if isinstance(reason, str) else reason.copy()
            log = "execution.log"
            if row.get("directory") and row.get("native_status") is not None:
                log = f"artifacts/{Path(row['directory']).name}/analysis.xml"
                if issue["code"] in {"missing_input", "unexpected_input", "progress", "frontend"}:
                    log = "artifacts/cppcheck.log"
                elif issue["code"] == "checker_report":
                    log = "artifacts/cppcheck_checkers.log"
            yield failure(**issue, profile=row["profile"], batch=row.get("batch"),
                          native_status=row.get("native_status"), log=log)


def assess_run(result, inventory=None):
    result = result.copy()
    runs = result["profiles"]
    counts, identifiers, advisory, patterns = Counter(), Counter(), Counter(), Counter()
    reasons = {}
    for row in runs:
        if row["state"] == "skipped":
            continue
        counts.update(row.get("counts", {}))
        patterns.update(row.get("callback_pattern_matches", {}))
        for item in row.get("diagnostics", []):
            identifiers[item["severity"], item["id"]] += item["count"]
            advisory[item["severity"], item["id"]] += item.get("advisory", 0)
        for identifier, explanations in row.get("dependency_reasons", {}).items():
            reasons.setdefault(identifier, set()).update(explanations)
        if reason := row.get("call_context_reason"):
            reasons.setdefault("unusedFunction", set()).add(reason)
        for rule in row.get("advisory_rules", []):
            reasons.setdefault(rule["id"], set()).add(rule["reason"])
    result["findings"] = sum(row.get("findings", 0) for row in runs)
    tool_messages = identifiers["information", "checkersReport"]
    finding_counts = counts.copy()
    finding_counts["information"] -= tool_messages
    for (kind, _), count in advisory.items():
        finding_counts[kind] -= count
    result["advisories"] = sum(advisory.values())
    result["counts"] = dict(counts)
    result["callback_pattern_matches"] = dict(patterns)
    result["coverage_notices"] = advisory["information", "missingIncludeSystem"]
    totals = Totals(finding_counts, identifiers, advisory, reasons)
    failures = list(result["failures"])
    failures.extend(profile_failures(runs))

    coverage = None
    if inventory is not None and inventory.compilations:
        finished = ((row["profile"], row["database_scope"], index) for row in runs
                    if row["state"] == "complete" and not row.get("failures")
                    for index in row["command_indices"])
        coverage = inventory.finish_commands(finished)
    outcome = AnalysisResult.assessed(
        "cppcheck", result["status"], findings=result["findings"], failures=failures,
        skipped=not coverage and not result["status"], coverage=coverage,
    )
    return result, totals, outcome
