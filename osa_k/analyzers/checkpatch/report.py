"""Publish the effective Checkpatch diagnostics alongside the native totals."""

from collections import Counter


def counts(rows):
    by_kind = Counter(row["severity"] for row in rows)
    return f"{by_kind['error']} errors, {by_kind['warning']} warnings, {by_kind['check']} checks"


def render(inputs, groups, ledger, output, active):
    """Render from the same occurrences used by the assessment and policy audit."""
    for entry, rows in zip(inputs, groups, strict=True):
        visible = []
        for event, row in zip(entry.diagnostics, rows, strict=True):
            level = "EXEMPT" if row["suppressed"] else event["severity"]
            message = f"{level}:{row['rule']}: {event['message']}".rstrip("\n") + "\n"
            if row["suppressed"]:
                declaration = ledger.declarations[row["matches"][0]]
                target = "policy layout" if declaration["scope"] == "layout" else (
                    f"{declaration['scope']} {declaration['target']}")
                message += f"  Reason ({target}): {row['reason']}\n"
            else:
                visible.append(row)
                active.append(message.encode(errors="surrogateescape").decode(errors="replace"))
            output.write((message + "\n").encode(errors="surrogateescape"))
        if entry.lines is not None:
            output.write((f"{entry.name} total (before exemptions): {counts(rows)}, {entry.lines} lines checked\n"
                          f"total (after policy): {counts(visible)}; "
                          f"{len(rows) - len(visible)} exempt diagnostics\n").encode(errors="surrogateescape"))


def summary(policy, reports, active, rows, result, mode, sources):
    status = result.status
    outcome = {"clean": "PASS", "findings": "FAIL"}.get(result.outcome, result.outcome.upper())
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
            lines.extend(item["message"] for item in result.failures)
    if failures:
        lines.extend(["Native tool errors:", failures])
    kinds = {"error": 0, "warning": 1, "check": 2}
    groups = Counter((row["severity"], row["rule"] or "unclassified") for row in visible)
    for (kind, rule), count in sorted(
        groups.items(), key=lambda row: (kinds[row[0][0]], -row[1], row[0][1])
    ):
        lines.append(f"{count:7} {kind.lower()}: [{rule}]")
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
