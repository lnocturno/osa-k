"""Render Cppcheck diagnostics, machine reports and input inventories."""

import json
import shlex
import textwrap

from osa_k.reporting.policy import integration_lines, exception_lines
from .diagnostics import SEVERITIES
from .settings import describe


def diagnostic_output(rows):
    order = {severity: index for index, severity in enumerate(SEVERITIES)}
    blocks = []
    for row in sorted(rows, key=lambda row: order[row["severity"]]):
        path = row["file"] or row.get("external_file") or "nofile"
        location = f"{path}:{row['line']}"
        if row["column"] is not None:
            location += f":{row['column']}"
        tag = f" [{row['rule']}]" if row["rule"] else ""
        line = f"{location}: {row['severity']}: {row['message']}{tag}"
        blocks.append("\n".join([line, *row["context"]]))
    return "\n\n".join(blocks)


def coverage_summary(result):
    runs = result["profiles"]
    lines, inventory = [], []
    for row in runs:
        label = row["profile"]
        if row.get("batch_count", 1) > 1:
            label += f" (batch {row['batch']}/{row['batch_count']})"
        inventory.append(f"\n=== {label}: {row['state']} ===")
        inventory.extend(f"SELECTED {name}" for name in row.get("selected_sources", []))
        inventory.extend(f"EXCLUDED_BY_POLICY {name}" for name in row.get("excluded_sources", []))
        if row.get("batch", 1) == 1:
            inventory.extend(f"NOT_IN_CONFIGURATION {name}" for name in row.get("not_in_project", []))
        if row["state"] == "skipped":
            lines.append(f"  {label}: skipped ({row['reason']})")
            inventory.append(row["reason"])
            continue
        selected = row.get("selected_sources", [])
        lines.append(
            f"  {label}: {row['mode']}; "
            f"{len(row.get('checked_sources', []))}/{len(selected)} C inputs announced; "
            f"native exit {row.get('native_status')}; status {row.get('status', 2)}"
        )
        if row.get("native_status_reason"):
            lines.append(f"    Native findings exit: {row['native_status_reason']}")
        if row.get("not_in_project") and row.get("batch", 1) == 1:
            omitted = row["not_in_project"]
            lines.append(
                f"    Outside selected build configuration: {len(omitted)} C files"
                " (see input inventory)"
            )
        for compiler in row.get("compiler_contexts", []):
            abi = compiler["platform"]
            sizes = abi["sizeof"]
            sign = "unsigned" if abi["default-sign"] == "u" else "signed"
            lines.append(
                f"    {compiler['compiler']}; {compiler['standard']}; "
                f"char={sign}, wchar_t={sizes['wchar_t']}, "
                f"pointer={sizes['pointer']} bytes"
            )
        checker = row.get("checker_coverage", {})
        if checker:
            active = (
                f"{checker['active']}/{checker['available']}"
                if checker["active"] is not None
                else "not reported"
            )
            critical = "present" if checker["critical_errors"] else "none reported"
            present = "present" if checker["report_present"] else "missing"
            lines.append(
                f"    Active checkers: {active}; critical errors: {critical}; "
                f"coverage report: {present}"
            )
    return lines, inventory


def finding_summary(result, totals):
    finding_counts = totals.findings
    identifiers, advisory = totals.identifiers, totals.advisory
    outcome = "PASS" if result["status"] == 0 else "FAIL" if result["status"] == 1 else "INCOMPLETE"
    headline = [f"Cppcheck: {outcome} (exit {result['status']})"]
    if result["outcome"] not in {"clean", "findings", "passed with advisories"}:
        headline.append(f"Run: {result['outcome']}")
    lines = [*headline, "", f"Findings: {result['findings']} (blocking)"]
    lines.append(
        "  "
        + " / ".join(
            f"{finding_counts[kind]} {label.lower()}" for kind, label in SEVERITIES.items()
        )
        + "."
    )
    severity_order = {kind: index for index, kind in enumerate(SEVERITIES)}
    for (kind, identifier), count in sorted(
        identifiers.items(), key=lambda item: (severity_order[item[0][0]], -item[1], item[0][1])
    ):
        count -= advisory[kind, identifier]
        if identifier != "checkersReport" and count:
            lines.append(f"{count:7} {kind}: [{identifier}]")
    return lines


def native_diagnostics(ctx, result):
    by_batch = {}
    for row in ctx.findings.rows:
        action = row["action"]
        by_batch.setdefault((action["profile"], action["batch"]), []).append(row)
    active, advice = [], []
    for batch in result["profiles"]:
        key = (batch["profile"], batch.get("batch"))
        rows = by_batch.get(key, [])
        label = f"{key[0]} (batch {key[1]}):"
        text = diagnostic_output(row for row in rows if not row["suppressed"])
        extra = batch.get("tool_messages", [])
        if text or extra:
            active.extend([label, *extra, text, ""])
        if ctx.process.verbose():
            details = diagnostic_output(row for row in rows if row["suppressed"])
            if details:
                advice.extend([label, details])
    return active or ["No active diagnostic text captured." if result["findings"] else "None."], advice


def exception_summary_lines(ctx, result, totals, verbose_advice):
    runs = result["profiles"]
    advisory, reasons = totals.advisory, totals.reasons
    patterns = result["callback_pattern_matches"]
    tool_messages = totals.identifiers["information", "checkersReport"]
    severity_order = {kind: index for index, kind in enumerate(SEVERITIES)}
    lines = []
    exceptions = result.get("inline_exceptions")
    exception_summary = (
        f"{len(exceptions)} declarations, not suppression hits."
        if exceptions is not None
        else "inventory unavailable."
    )
    details = []
    lines.extend(
        ["", f"Coverage notices: {result['coverage_notices']} (matched non-blocking header rules)"]
    )
    if result["coverage_notices"]:
        details.append("  [missingIncludeSystem]: exact reviewed external include sites.")
        details.append("  Their bodies are not analyzed; an omitted header is not an API model.")
        for row in runs:
            for reason, count in row.get("coverage_groups", {}).items():
                label = reason.split(". ", 1)[0].rstrip(".")
                details.extend(
                    textwrap.wrap(
                        f"{row['profile']}: {count} - {label}.",
                        width=96,
                        initial_indent="  ",
                        subsequent_indent="    ",
                    )
                )
    nonblocking = result["advisories"] - result["coverage_notices"]
    lines.extend([f"Non-blocking diagnostics: {nonblocking} (matched project rules)"])
    for (kind, identifier), count in sorted(
        advisory.items(), key=lambda item: (severity_order[item[0][0]], -item[1], item[0][1])
    ):
        if count and identifier != "missingIncludeSystem":
            details.append(f"{count:7} {kind}: [{identifier}]")
            details.extend(
                textwrap.wrap(
                    " ".join(sorted(reasons[identifier])),
                    width=96,
                    initial_indent="        ",
                    subsequent_indent="        ",
                )
            )
    for name, count in sorted(patterns.items()):
        details.append(f"  Callback pattern {name}: {count} matched diagnostics (non-blocking).")
    details.append("")
    details.extend(integration_lines(describe(ctx.settings), compact=not ctx.process.verbose()))
    policy_command = shlex.join(["osa-k", "policy", "--root", str(ctx.root),
                                 "--config-dir", str(ctx.project.paths.config_dir)])
    details.extend(
        [
            "",
            "Analysis notes:",
            f"  Tool coverage: {tool_messages} checkersReport messages (not findings).",
            "  Project headers are analyzed through their C consumers.",
            f"  Native inline exceptions: {exception_summary}",
            "  Native suppression hit counts: unavailable (messages are not emitted).",
            f"  Policy and models: {policy_command} show cppcheck",
            f"  All exceptions: {policy_command} exceptions cppcheck.",
        ]
    )
    details.extend(verbose_advice)
    lines.append(ctx.reports.report_section("Exception and model details", details))
    return lines


def report(ctx, result, totals):
    runs = result["profiles"]
    exceptions = result.get("inline_exceptions")
    coverage_lines, inventory = coverage_summary(result)
    if ctx.sources.compilations:
        details = ctx.sources.compilation_details(ctx.project.ops.targets)
        commands = details["inputs"]
        counts = {key: sum(len(row[key]) for row in commands)
                  for key in ("completed", "selected", "excluded")}
        coverage_lines[:0] = [
            f"Commands completed {counts['completed']}/{counts['selected']}, "
            f"excluded by policy {counts['excluded']}",
            f"C files completed {len(ctx.sources.completed)}/{len(ctx.sources.selected)}, "
            f"excluded by policy {len(details['policy_excluded'])}, inactive {len(details['inactive'])}, "
            f"other targets {len(details['other_targets'])}, unobserved {len(details['unobserved'])}",
            *(f"  {item['profile']} ({item['target']}): {len(item['completed'])}/{len(item['selected'])} "
              f"commands, {len(item['sources'])} selected files" for item in commands),
        ]
        for item in commands:
            if context := item.get("call_context"):
                coverage_lines.append(
                    f"  {item['profile']} call context (separate from coverage): "
                    f"{len(context['completed'])}/{len(context['selected'])} commands, "
                    f"{len(context['missing'])} missing files")
    lines = finding_summary(result, totals)
    active, verbose_advice = native_diagnostics(ctx, result)
    lines.append(ctx.reports.report_section("Active diagnostics", active))
    failures = [f"INCOMPLETE: {failure}" for failure in result["failures"]]
    for row in runs:
        failures.extend(
            f"INCOMPLETE [{row['profile']}, batch {row.get('batch', '-')}]: "
            f"{failure['message'] if isinstance(failure, dict) else failure}" for failure in row.get("failures", [])
        )
    if failures:
        lines.append(ctx.reports.report_section("Analysis failures", failures))
    lines.append(ctx.reports.report_section("Coverage and completion", coverage_lines))
    lines.extend(exception_summary_lines(ctx, result, totals, verbose_advice))
    ctx.reports.log_path("cppcheck.json").write_text(json.dumps(result, indent=2) + "\n")
    ctx.reports.log_path("cppcheck.inputs.log").write_text("\n".join(inventory) + "\n")
    ctx.reports.log_path("cppcheck.exceptions.log").write_text(
        "Native source declarations; actual matches depend on analyzed configurations.\n"
        + "\n".join(
            exception_lines(exceptions)
            if exceptions is not None
            else ["Inventory unavailable; see the run status and failures."]
        )
        + "\n"
    )
    ctx.reports.report_summary("\n".join(lines) + "\n")
