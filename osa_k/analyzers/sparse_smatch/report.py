"""Publish the summary and machine-readable result for a module check."""

from collections import Counter
from pathlib import Path

from osa_k.runtime.files import write_record


def coverage_lines(result):
    counts = result["coverage"]
    target = result["requested_file"]
    yield "Execution scope: full Kbuild"
    yield f"Diagnostic selection: {target or 'all selected sources'}"
    yield f"Physical checker calls completed: {counts['physical_completed']}/{result['check_steps']}"
    yield f"Translation units completed: {counts['completed_units']}/{counts['selected_units']}"
    yield f"Unique C files completed: {counts['completed_files']}"
    if target and target.endswith(".c"):
        yield f"Requested C files completed: {int(counts['requested_file_completed'])}/1"
    yield f"Headers in scope: {counts['selected_headers']} (inclusion not verified)"
    yield f"Policy exclusions (checker calls): {sum(counts['skipped'].values())}"
    yield f"Selected C files not observed in this build: {len(result['not_built'])}"
    if len(result["not_built"]) > 5:
        groups = Counter(str(Path(name).parent) for name in result["not_built"])
        yield "Largest groups: " + ", ".join(f"{path} ({n})" for path, n in groups.most_common(5))
    yield f"Capability probes: {counts['probes']}"
    yield f"Kbuild: {'FAIL' if result['make_status'] else 'PASS'} (exit {result['make_status']})"
    yield (f"Checker failures: {counts['checker_failures']}, "
           f"record/coverage failures: {counts['record_failures']}, "
           f"frontend errors: {len(result['frontend_errors'])}")


def report(ctx, tool, result):
    """Render the summary from the same result saved for offline readers."""
    write_record(ctx.reports.log_path(tool + ".json", truncate=False), result)
    lines = [
        f"{tool.capitalize()}: {'FAIL' if result['exit_status'] else 'PASS'}; "
        f"analysis {result['state']}"
    ]
    if "make_status" not in result:
        lines.append(
            "No module sources selected; nothing to check."
            if result["state"] == "skipped"
            else "No completed module analysis; inspect preparation and build output."
        )
        if result.get("failures"):
            lines.append(ctx.reports.report_section("Analysis failures", result["failures"]))
        if result.get("build_messages"):
            lines.append(
                ctx.reports.report_section("Build/environment messages", result["build_messages"])
            )
    else:
        lines.append(f"Source findings: {result['findings']}")
        selected = (
            (ctx.reports.directory / (tool + ".selected.log"))
            .read_text(errors="replace")
            .splitlines()
        )
        # Frontend failures outside the selected source scope still block analysis.
        diagnostics = selected + [
            line for line in result["frontend_errors"] if line not in selected
        ]
        lines.append(ctx.reports.report_section("Active diagnostics", diagnostics or ["None."]))
        if result["failures"]:
            lines.append(ctx.reports.report_section("Analysis failures", result["failures"]))
        lines.append(ctx.reports.report_section("Coverage and completion", list(coverage_lines(result))))
        messages = list(dict.fromkeys(result["build_messages"] + result["build_notices"]))
        if messages:
            lines.append(
                ctx.reports.report_section(
                    "Build/environment messages",
                    [
                        "Separate from analyzer findings:",
                        *messages,
                    ],
                )
            )
        if result["not_built"]:
            lines.append(
                ctx.reports.report_section(
                    "Selected C files not observed in this build", result["not_built"]
                )
            )
    ctx.reports.report_summary("\n".join(lines) + "\n")
