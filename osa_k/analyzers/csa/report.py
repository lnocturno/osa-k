"""Render the CSA summary from the run and its input records."""

from collections import Counter
from pathlib import Path



def diagnostic_line(row):
    return (
        f"{row['file']}:{row['line']}:{row['column']}: warning: {row['message']} [{row['checker']}]"
    )


def summary(ctx, result, records):
    raw = [row for record in records for row in record["findings"]]
    found = [row for row in raw if row.get("disposition", "active") == "active"]
    headers = [row for row in raw if row.get("disposition") == "excluded_headers"]
    external = [row for row in raw if row.get("disposition") == "kernel"]
    suppressed = [row for row in raw if row.get("disposition") == "suppressed"]
    anchors = sum(row.get("disposition") == "anchor" for row in raw)
    counts = Counter(row["checker"] for row in found)
    complete = sum(record["state"] == "complete" for record in records)
    lines = [
        f"CSA: {result['state']} (exit {result['status']})",
        "Self-test: "
        + result.get("self_test", {}).get("state", "not completed")
        + " (four intentional control findings are separate from project results)",
        "Build context: " + result.get("context", "not collected"),
        f"Inputs: {complete}/{len(result['selected'])} completed commands; "
        f"{len(result['excluded'])} commands excluded by scope.",
        f"Eligible C files only in other targets: {len(result.get('other_targets', []))}",
        f"Eligible C files outside this database: {len(result['unconfigured'])} "
        "(listed in csa.json; not claimed as analyzed).",
        f"Findings: {len(found)}; execution/coverage failures: {len(result['failures'])}",
    ]
    lines += [
        f"Native findings: {len(raw)}; kernel findings excluded by policy: {len(external)}; "
        f"excluded header findings: {len(headers)}; source exception matches: {len(suppressed)}; "
        f"exact excerpt matches: {anchors}"
    ]
    if result.get("kernel_roots"):
        lines += ["Kernel diagnostic roots: " + ", ".join(result["kernel_roots"])]
    lines += [f"  {count:5d} [{checker}]" for checker, count in sorted(counts.items())]
    if found:
        lines.append(
            ctx.reports.report_section(
                "Active diagnostics", [diagnostic_line(row) for row in found]
            )
        )
    if headers:
        lines.append(ctx.reports.report_section(
            "Excluded project headers", [diagnostic_line(row) + " — " + row["reason"] for row in headers]
        ))
    if external:
        lines.append(
            ctx.reports.report_section(
                "Kernel findings (non-blocking policy exceptions)",
                [diagnostic_line(row) for row in external],
            )
        )
    if suppressed:
        lines.append(
            ctx.reports.report_section(
                "Source exception matches",
                [
                    diagnostic_line(row)
                    + "\n  "
                    + row["exception"]["file"]
                    + ":"
                    + str(row["exception"]["comment_line"])
                    + ": "
                    + row["reason"]
                    for row in suppressed
                ],
            )
        )
    if result.get("unmatched_exceptions"):
        lines.append(
            ctx.reports.report_section(
                "Source exceptions without a match in this configuration",
                [
                    f"{entry['file']}:{entry['comment_line']}: [{entry['rule']}] {entry['reason']}"
                    for entry in result["unmatched_exceptions"]
                ],
            )
        )
    if result["failures"]:
        lines.append(ctx.reports.report_section("Analysis failures", result["failures"]))
        for record in records:
            if record["failures"] and Path(record["log"]).is_file():
                lines.append(
                    ctx.reports.report_section(
                        record["file"], Path(record["log"]).read_text().splitlines()[-20:]
                    )
                )
    lines += [
        "Coverage: real headers; each translation unit analyzed independently (no CTU).",
        "Successful command completion does not prove exhaustive path exploration.",
        "Project findings block unless matched by an exact source exception. "
        "All native findings remain in logs and plists.",
        "Build warnings remain visible. A failed build blocks analysis.",
        f"Evidence: {result['directory']}",
        "  csa.json: inputs, adaptations and statuses. See report findings and inputs/ for native logs and plists.",
    ]
    return "\n".join(lines) + "\n"
