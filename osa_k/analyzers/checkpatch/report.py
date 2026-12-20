"""Publish the effective Checkpatch diagnostics alongside the native totals."""

from collections import Counter

from .diagnostics import DIAGNOSTIC


def active_diagnostics(effective):
    # Keep native locations and source context visible without requiring V=1.
    active = []
    printing = False
    for line in effective.splitlines():
        if DIAGNOSTIC.match(line):
            printing = True
        elif not line.strip() or line.startswith(("EXEMPT:", "total: ")):
            if printing:
                active.append("")
            printing = False
        if printing:
            active.append(line)
    return active


def summary(policy, reports, path, rows, result, mode, sources):
    status = result.status
    outcome = {"clean": "PASS", "findings": "FAIL"}.get(result.outcome, result.outcome.upper())
    effective = path.read_text(errors="replace")
    visible = [row for row in rows if not row["suppressed"]]
    counts = Counter(row["severity"] for row in visible)
    original = Counter(row["severity"] for row in rows)
    exempt = Counter(row["rule"] for row in rows if row["suppressed"])
    disabled = len(policy["disabled_checks"])
    lines = [
        f"Checkpatch: {outcome} (exit {status})",
        f"Findings: {counts['error']} active errors / {counts['warning']} warnings / "
        f"{counts['check']} checks",
    ]
    errors = reports.log_path("checkpatch.stderr.log", truncate=False)
    failures = errors.read_text(errors="replace") if errors.is_file() else ""
    if status != result.driver_status:
        lines.append(f"Driver exit: {result.driver_status}")
    if not visible and status:
        lines.append(f"The command failed without active diagnostics (exit {status}).")
        if not failures:
            lines.extend(effective.splitlines()[-24:])
    if failures:
        lines.extend(["Native tool errors:", failures])
    kinds = {"error": 0, "warning": 1, "check": 2}
    groups = Counter((row["severity"], row["rule"] or "unclassified") for row in visible)
    for (kind, rule), count in sorted(
        groups.items(), key=lambda row: (kinds[row[0][0]], -row[1], row[0][1])
    ):
        lines.append(f"{count:7} {kind.lower()}: [{rule}]")
    active = active_diagnostics(effective)
    lines.append(reports.report_section("Active diagnostics", active or ["None."]))
    coverage = result.coverage
    details = [f"Mode: {mode}"]
    if sources is not None:
        label, available, selected = sources
        details.extend([f"{label} source files: {available}", f"Selected source files: {selected}",
                        f"Excluded source files: {available - selected}"])
    unit = "patches" if coverage.unit == "patch" else "files"
    details.extend([f"Completed {unit}: {coverage.completed}/{coverage.selected}",
                    f"Disabled categories: {disabled}"])
    lines.append(reports.report_section("Coverage and completion", details))
    lines.append(f"Non-blocking diagnostics: {exempt.total()} (matched source/policy exceptions)")
    details = [
        f"Native diagnostics before local exceptions: {original['error']} errors / "
        f"{original['warning']} warnings / {original['check']} checks"
    ]
    for rule, count in sorted(exempt.items()):
        details.append(f"{count:7} [{rule}]")
    details.append(
        "Full diagnostics: checkpatch.out; exception matches: checkpatch.effective.out"
    )
    lines.append(reports.report_section("Exception details", details))
    reports.report_summary("\n".join(lines) + "\n")
