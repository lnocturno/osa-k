"""Collect rule findings and render the analysis summary."""

from compression import zstd
import json
from collections import Counter
from pathlib import Path

from .exceptions import matching_exceptions


def worker_findings(ctx, entries, rule, path, reports):
    root = ctx.root
    for line, name, number, column, message in reports:
        source = (root / name).resolve()
        if ctx.scope.exclusion(source):
            continue
        if source.is_relative_to(root):
            name = source.relative_to(root).as_posix()
        elif (root / name).is_relative_to(root) and ".." not in Path(name).parts:
            # An in-tree symlink can point to an external header.
            name = str(source)
        matches = matching_exceptions(entries, rule, name, int(number))
        yield dict(rule=rule, file=name, line=int(number), column=column,
                             message=message, matches=matches, exception=matches[0] if matches else None,
                             native=line, worker=str(path))


def collect(ctx, runs, entries):
    findings, incomplete = [], []
    notices, limits = Counter(), {}
    for run in runs:
        rule = run["rule"]
        directory = Path(run["directory"])
        with zstd.open(directory / "groups.json.zst") as stream:
            workers = json.load(stream)
        if not workers or len(workers) != run["groups"]:
            raise ValueError(f"Incomplete worker records for {rule}")
        for index, worker in enumerate(workers):
            path = directory / f"worker-{index:03d}.log"
            for item in worker["coverage_limits"]:
                key = item["file"], item["line"], item["message"]
                del item["excerpt"]
                group = limits.setdefault(key, dict(item, occurrences=0, rules=Counter()))
                group["occurrences"] += 1
                group["rules"][rule] += 1
            notices.update((rule, item["message"], item["reason"]) for item in worker["tool_warnings"])
            incomplete.extend(dict(rule=rule, message=line, worker=str(path))
                              for line in worker["failures"])
            if worker["native_status"]:
                incomplete.append(dict(rule=rule, message=f"native exit {worker['native_status']}",
                                       worker=str(path)))
            findings.extend(worker_findings(ctx, entries, rule, path, worker["reports"]))
    messages = [dict(rule=rule, message=line, reason=reason, occurrences=count)
                for (rule, line, reason), count in sorted(notices.items())]
    return dict(findings=findings, tool_warnings=messages, incomplete=incomplete,
                coverage_limits=[limits[key] for key in sorted(limits)])


def summary(ctx, result, files, runs, skipped, entries, status, *, verbose=False):
    active = [row for row in result["findings"] if not row["exception"]]
    exempt = [row for row in result["findings"] if row["exception"]]
    failed = sum(bool(run["status"]) for run in runs)
    outcome = "FAIL" if status else "PASS"
    lines = [f"Coccinelle: {outcome}; {len(active)} active findings"]
    counts = Counter(row["rule"] for row in active)
    lines.extend(f"  {count:5d} [{rule}]" for rule, count in sorted(counts.items()))
    diagnostics = []
    for row in active:
        column = f":{row['column']}" if row.get("column") else ""
        diagnostics.append(f"{row['file']}:{row['line']}{column}: "
                           f"[{row['rule']}] {row['message']}")
        diagnostics.append("")
    lines.append(ctx.reports.report_section("Active diagnostics", diagnostics or ["None."]))
    failures = Counter((row["rule"], row["message"]) for row in result["incomplete"])
    if failures:
        lines.append(ctx.reports.report_section("Analysis failures", [
            f"INCOMPLETE [{rule}]: {message} ({count} workers)"
            for (rule, message), count in sorted(failures.items())
        ]))
    limitations = result["coverage_limits"]
    total = sum(row["occurrences"] for row in limitations)
    definitions = {(row["file"], row["line"]) for row in result["coverage_limits"]}
    coverage = [f"Coverage: {len(files)} source inputs",
                f"Rules: {len(runs)} invocations; {len(skipped)} unsupported rules skipped; "
                f"{failed} rules failed",
                f"Non-blocking macro definition errors: {total} occurrences; "
                f"{len(definitions)} definitions",
                "Limits: macro bodies and _Generic associations are not exhaustively analyzed; "
                "no synthetic macro contexts are checked.",
                "Parser hints and iterator expansions do not prove compiler ABI "
                "or runtime behavior."]
    lines.append(ctx.reports.report_section("Coverage and completion", coverage))
    if limitations:
        details = sorted({row["reason"] for row in result["coverage_limits"]})
        details.extend(f"{row['file']}:{row['line']}: {row['message']} "
                       f"[{row['name']}] ({row['occurrences']} occurrences)" for row in limitations)
        details.append("Original error excerpts remain in worker logs and worker JSON files.")
        lines.append(ctx.reports.report_section("Macro coverage limitations", details))
    notices = result["tool_warnings"]
    environment = [f"Tool compatibility notices: {sum(row['occurrences'] for row in notices)} occurrences"]
    for row in notices:
        environment += [f"  [{row['rule']}] {row['message']} ({row['occurrences']} occurrences)",
                        f"    {row['reason']}"]
    lines.append(ctx.reports.report_section("Environment messages", environment))
    lines.append(f"Excepted findings: {len(exempt)}")
    details = [f"  {count:5d} [{rule}]" for rule, count in sorted(
        Counter(row["rule"] for row in exempt).items())]
    if verbose:
        for row in exempt:
            details.extend([f"{row['file']}:{row['line']}: [{row['rule']}] {row['message']}",
                            f"  {row['exception']['reason']}"])
    matched = {(entry["file"], entry["comment_line"]) for row in exempt
               for entry in row["matches"]}
    selected_rules = {run["rule"] for run in runs}
    selected_entries = [entry for entry in entries if entry["rule"] in selected_rules]
    unmatched = [entry for entry in selected_entries
                 if (entry["file"], entry["comment_line"]) not in matched]
    lines.append(f"Inline exceptions: {len(matched)}/{len(selected_entries)} eligible declarations "
                 f"matched; {len(unmatched)} unmatched (see findings.json)")
    for run in runs:
        details.extend(f"Rule adaptation [{run['rule']}]: {change}"
                       for change in run["adaptation"]["changes"])
    if skipped:
        details.append("Unsupported report rules: " + ", ".join(item["rule"] for item in skipped))
    details.append("Evidence: findings.json, rules.json, source input lists and original "
                   "worker logs in the report directory.")
    lines.append(ctx.reports.report_section("Exception and rule details", details))
    result["unmatched_exceptions"] = unmatched
    return "\n".join(lines) + "\n"
