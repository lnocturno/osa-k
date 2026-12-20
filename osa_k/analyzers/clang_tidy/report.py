"""Render the clang-tidy summary from the run and its input records."""

from collections import Counter
from pathlib import Path

from osa_k.analyzers.clang_common.findings import unique_findings


def summary(ctx, result, records):
    raw = [row for record in records for row in record["findings"]]
    unique = unique_findings(raw)
    active = [row for row in unique.values() if row.get("disposition", "active") == "active"]
    counts = Counter(row["checker"] for row in active)
    states = Counter(row.get("disposition", "active") for row in unique.values())
    lines = [
        f"Clang-tidy: {result['state']} (exit {result['status']})",
        "Build context: " + result.get("context", "not collected"),
        f"Inputs: {sum(row['state'] == 'complete' for row in records)}/"
        f"{len(result['selected'])} completed commands; "
        f"{len(result['excluded'])} commands excluded by scope.",
        f"Eligible C files only in other targets: {len(result.get('other_targets', []))}",
        f"Eligible C files outside this database: {len(result['unconfigured'])} "
        "(listed in clang-tidy.json; not claimed as analyzed).",
        f"Active findings: {len(active)} unique; {len(raw)} native occurrences total; "
        f"execution/coverage failures: {len(result['failures'])}.",
    ]
    lines += [f"  {count:5d} [{checker}]" for checker, count in sorted(counts.items())]
    lines += [
        f"Non-blocking policy matches: {sum(v for k, v in states.items() if k != 'active')} "
        "unique (see report findings for diagnostics and reasons).",
        f"Native NOLINT declarations: {len(result.get('source_exceptions', []))}; "
        "native suppression omits findings before output; declarations are not hit counts.",
    ]
    excluded = Counter(
        (row["disposition"], row["checker"])
        for row in unique.values()
        if row.get("disposition", "active") != "active"
    )
    lines += [
        f"  {count:5d} [{checker}] ({state})"
        for (state, checker), count in sorted(excluded.items())
    ]
    if active:
        examples = []
        for checker in sorted(counts):
            group = [row for row in active if row["checker"] == checker]
            examples.extend(
                f"{row['file']}:{row['line']}:{row['column']}: warning: "
                f"{row['message']} [{checker}]"
                for row in group[:3]
            )
            if len(group) > 3:
                examples.append(f"  {len(group) - 3} more [{checker}]; see full diagnostics.")
        lines.append(
            ctx.reports.report_section("Diagnostic examples (up to three per check)", examples)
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
        "Coverage: configured C inputs and real headers; selected checks only; "
        "no clang-analyzer checks or automatic fixes.",
        "Build warnings remain visible. A failed build blocks analysis.",
        f"Evidence: {result['directory']}",
        "  clang-tidy.json: inputs, adaptations and statuses. See inputs/ for "
        "native logs, YAML diagnostics and native completion profiles.",
    ]
    return "\n".join(lines) + "\n"
