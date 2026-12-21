"""Classify Cppcheck diagnostics and determine the outcome of one profile."""

import fnmatch
import xml.etree.ElementTree as ET
import re
from collections import Counter, defaultdict

from osa_k.reporting.result import failure
from .callbacks import matches_callback
from .exceptions import FRONTEND_IDS, PROTECTED_IDS
from .system_headers import matches_include

SEVERITIES = {
    "error": "ERRORS",
    "warning": "WARNINGS",
    "portability": "PORTABILITY",
    "performance": "PERFORMANCE",
    "style": "STYLE",
    "information": "INFORMATION",
}
# Keep ordinary CLI failures (exit 1) distinct from native findings.
FINDINGS_EXIT = 3


def coverage(ctx, progress, sources):
    """Check native input announcements and completion, keeping the raw evidence."""
    announced = set()
    completed = []
    for line in progress.splitlines():
        match = re.match(r"Checking (.+?)(?: \.\.\.|:)", line)
        if match:
            announced.add(str((ctx.root / match[1]).resolve()))
        match = re.match(r"(\d+)/(\d+) files checked", line)
        if match:
            completed.append(tuple(map(int, match.groups())))
    expected = set(sources)
    failures = [failure(f"No Cppcheck input announcement: {name}", "missing_input", input=name)
                for name in sorted(expected - announced)]
    failures += [failure(f"Unexpected Cppcheck input: {name}", "unexpected_input", input=name)
                 for name in sorted(announced - expected)]
    # A single-file native run need not print a multi-file completion counter.
    if completed:
        done, total = completed[-1]
        complete = done == total and done >= len(expected)
    else:
        complete = len(expected) == 1
    if not complete:
        failures.append(failure("Cppcheck did not report completion of all selected inputs", "progress"))
    return sorted(announced), failures


def matches_exit_path(root, filename, rule):
    """Match the spelling sent to Cppcheck, before resolving aliases."""
    native = root / filename
    if "native_files" in rule:
        return str(native) in rule["native_files"]
    if "line" in rule:
        return native == root / rule["file"]
    if not native.is_relative_to(root):
        return False
    # Native * and ? stop at directory boundaries. Only ** crosses them.
    # Character classes accepted by the policy matcher are literal here.
    pattern = re.escape(rule["file"]).replace(r"\*\*", ".*")
    pattern = pattern.replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
    return re.fullmatch(pattern, native.relative_to(root).as_posix()) is not None


def matches_advice(ctx, rule, name, location, message, note):
    if "pattern" in rule:
        return matches_callback(ctx.root, rule, name, location, message, note)
    if "unmatched_id" in rule:
        return (
            rule["file"] == name
            and rule["line"] == location
            and message == f"Unmatched suppression: {rule['unmatched_id']} [unmatchedSuppression]"
        )
    if "header" in rule:
        return matches_include(rule, name, location, message)
    return fnmatch.fnmatchcase(name, rule["file"])


def source_path(root, filename, copies):
    path = root / filename
    return root / copies[str(path)] if str(path) in copies else path.resolve()


def read_xml(data):
    """Reject partial reports before classifying any native findings."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise ValueError(f"Malformed Cppcheck XML: {error}") from error
    tools = root.findall("cppcheck")
    errors = root.findall("errors")
    if (root.tag != "results" or root.get("version") != "2" or len(tools) != 1
            or not tools[0].get("version") or len(errors) != 1):
        raise ValueError("Expected Cppcheck XML version 2 with a tool version and errors")
    rows = []
    for node in errors[0]:
        if (node.tag != "error" or not node.get("id") or not node.get("msg")
                or node.get("severity") not in SEVERITIES):
            raise ValueError("Incomplete Cppcheck diagnostic")
        locations = []
        for location in node.findall("location"):
            if (not location.get("file") or not location.get("line", "").isdecimal()
                    or not location.get("column", "0").isdecimal()):
                raise ValueError("Invalid Cppcheck location")
            locations.append(location.attrib)
        row = dict(node.attrib, locations=locations)
        if row["id"] == "unusedFunction":
            symbols = node.findall("symbol")
            row["symbol"] = symbols[0].text if len(symbols) == 1 else None
        rows.append(row)
    return rows


def checker_summary(rows):
    """Assess metadata independently so critical errors retain their diagnostics."""
    reports = [row for row in rows if row["id"] == "checkersReport"]
    if not reports:
        return None, None
    row = reports[0]
    active = re.search(r"\bActive checkers: (\d+)/(\d+)\b", row["msg"])
    if (len(reports) != 1 or row["locations"] or row["severity"] != "information" or not active
            or not 0 < int(active[1]) <= int(active[2])):
        raise ValueError("Invalid Cppcheck checker summary")
    return int(active[1]), int(active[2])


def position(location):
    column = location.get("column")
    return f"{location['file']}:{location['line']}" + (f":{column}" if column else "")


def message(row):
    prefix = "inconclusive: " if row.get("inconclusive") == "true" else ""
    return f"{prefix}{row['msg']} [{row['id']}]"


def render(row):
    locations = row["locations"]
    site = position(locations[0]) if locations else "nofile:0"
    yield f"{site}: {row['severity']}: {message(row)}"
    for item in locations[1:]:
        yield f"{position(item)}: note: {item.get('info', '')}"


def declaration(ctx, item):
    record = {key: value for key, value in item.items() if key != "native_files"}
    return dict(record, scope="advisory", rule=item["id"], **ctx.findings.location(ctx.root, item.get("file")))


def capture(ctx, result, row, matched, paths, excluded):
    rule = row["id"]
    if rule == "checkersReport":
        return
    matches = []
    for item in matched:
        if "advisory_index" in item:
            key = f"advisories/{item['advisory_index']}"
            item = ctx.rules["advisories"][item["advisory_index"]]
        elif item in ctx.rules["advisories"]:
            key = f"advisories/{ctx.rules['advisories'].index(item)}"
        else:
            offset = result["advisory_rules"].index(item)
            key = f"advisory/{result['profile']}/{result['batch']}/{offset}"
        if key not in matches:
            matches.append(ctx.findings.declare(key, declaration(ctx, item)))
    if excluded:
        key = f"dependency/{result['profile']}/{result['batch']}/{len(ctx.findings.rows)}"
        matches.append(ctx.findings.declare(key, dict(scope="dependency", rule=rule, reason=excluded)))
    notes = []
    locations = row["locations"]
    for path, site in zip(paths[1:], locations[1:], strict=True):
        filename = path.relative_to(ctx.root) if path.is_relative_to(ctx.root) else path
        notes.append(f"{position(dict(site, file=filename))}: note: {site.get('info', '')}")
    action = dict(profile=result["profile"], batch=result["batch"], target=result["build_target"])
    site = locations[0] if locations else {}
    text = ("inconclusive: " if row.get("inconclusive") == "true" else "") + row["msg"]
    ctx.findings.add(**ctx.findings.location(ctx.root, paths[0] if paths else None),
                     severity=row["severity"], rule=rule, line=int(site.get("line", 0)),
                     column=int(site["column"]) if "column" in site else None,
                     message=text, context=notes, matches=matches, action=action)


def advice_key(identifier, name, line):
    # Only generated include advice is always tied to an exact source site.
    return (identifier, name, line) if identifier == "missingIncludeSystem" else (identifier,)


def index_advice(rules):
    """Keep the original order of all matching declarations at an include site."""
    by_site = defaultdict(list)
    for rule in rules:
        by_site[advice_key(rule["id"], rule["file"], rule.get("line"))].append(rule)
    return by_site


def matching_rules(ctx, row, paths, rules, lines):
    locations = row["locations"]
    severity, identifier = row["severity"], row["id"]
    source = paths[0] if paths else None
    name = (source.relative_to(ctx.root).as_posix()
            if source and source.is_relative_to(ctx.root) else str(source))
    native = locations[0]["file"] if locations else ""
    line = int(locations[0]["line"]) if locations else 0
    note = lines[1] if len(lines) > 1 else ""
    if not source or severity == "error":
        return []
    return [
        rule for rule in rules.get(advice_key(identifier, name, line), ())
        if (matches_exit_path(ctx.root, native, rule) if "native_files" in rule
             else source.is_relative_to(ctx.root))
        and (all(str(path) == rule["file"] for path in paths) if "advisory_index" in rule
             else matches_advice(ctx, rule, name, line, message(row), note))
    ]


def record_dependency(result, identifier, excluded):
    if excluded and result is not None:
        reasons = result.setdefault("dependency_reasons", {}).setdefault(identifier, [])
        if excluded not in reasons:
            reasons.append(excluded)
        result["dependency_notices"] = result.get("dependency_notices", 0) + 1


def diagnostics(ctx, rows, rules=(), *, coverage_groups=None, result=None):
    counts, identifiers, frontend = Counter(), Counter(), []
    advisory, patterns = Counter(), Counter()
    copies = result.get("dependency_files", {}) if result is not None else {}
    advice = index_advice(rules)
    for row in rows:
        severity, identifier = row["severity"], row["id"]
        counts[severity] += 1
        identifiers[severity, identifier] += 1
        locations = row["locations"]
        paths = [source_path(ctx.root, site["file"], copies) for site in locations]
        native = locations[0]["file"] if locations else ""
        lines = list(render(row))
        matched = matching_rules(ctx, row, paths, advice, lines)
        excluded = None
        if not matched and identifier not in PROTECTED_IDS:
            excluded = ctx.scope.diagnostic_exclusion(paths)
        if result is not None:
            capture(ctx, result, row, matched, paths, excluded)
        if matched or excluded:
            advisory[severity, identifier] += 1
        if matched:
            first = matched[0]
            if (result is not None and identifier != "unmatchedSuppression"
                    and not any(matches_exit_path(ctx.root, native, rule) for rule in matched)):
                result.setdefault("unexplained_advice", []).append(lines[0])
            if "pattern" in first:
                patterns[first["pattern"]] += 1
            if "header" in first and coverage_groups is not None:
                coverage_groups[first["reason"]] += 1
        record_dependency(result, identifier, excluded)
        if identifier in FRONTEND_IDS or identifier in {"missingInclude", "missingIncludeSystem"} and not matched:
            frontend.append(failure(lines[0], "frontend", input=native or None))
    return counts, identifiers, frontend, advisory, patterns


def inspect_progress(progress_text, result, failures):
    for line in progress_text.splitlines():
        if line.strip() and not re.fullmatch(r"(?:Checking .+ \.\.\.|\d+/\d+ files checked(?: \d+% done)?)\s*", line):
            result.setdefault("tool_messages", []).append(line)
            if line.startswith(("cppcheck: error:", "cppcheck: warning:", "Failed to", "Internal error")):
                failures.append(failure(line, "frontend"))


def inspect_checkers(checker_report, rows, result, failures):
    checker_text = checker_report.read_text(errors="replace") if checker_report.is_file() else ""
    if ("No critical errors encountered." not in checker_text or "There were critical errors" in checker_text
            or not re.search(r"^Yes\s+\S+", checker_text, re.MULTILINE)):
        failures.append(failure("Incomplete checker report or critical errors", "checker_report"))
    try:
        active, available = checker_summary(rows)
    except ValueError as error:
        failures.append(failure(str(error), "checker_report"))
        active = available = None
    result["checker_coverage"] = {
        "active": active,
        "available": available,
        "critical_errors": "There were critical errors" in checker_text,
        "report_present": bool(checker_text.strip()),
    }


def assess(ctx, result, progress_text, analysis, checker_report, log):
    """Reconcile native status with input coverage, frontend errors and findings."""
    result["checked_sources"], failures = coverage(ctx, progress_text, result["selected_sources"])
    try:
        rows = read_xml(analysis.read_bytes())
    except ValueError as error:
        failures.append(failure(str(error), "xml"))
        rows = []
        result["tool_messages"] = analysis.read_text(errors="replace").splitlines()
    with log.open("a", errors="backslashreplace") as stream:
        for row in rows:
            print(*render(row), sep="\n", file=stream)
        for text in result.get("tool_messages", ()):
            print(text, file=stream)
    inspect_progress(progress_text, result, failures)
    coverage_groups = Counter()
    counts, identifiers, frontend, advisory, patterns = diagnostics(
        ctx, rows, result["advisory_rules"], coverage_groups=coverage_groups, result=result
    )
    result["coverage_groups"] = dict(coverage_groups)
    result["callback_pattern_matches"].update(patterns)
    failures.extend(frontend)
    inspect_checkers(checker_report, rows, result, failures)
    native = result["native_status"]
    if native not in (0, FINDINGS_EXIT) or (native and not counts):
        failures.append(failure(f"Cppcheck execution failed (exit {native})", "native_exit"))
    findings = sum(
        count for (_, identifier), count in identifiers.items() if identifier != "checkersReport"
    ) - sum(advisory.values())
    # Cppcheck 2.22 reports unmatched annotations after ordinary exit-code suppression
    # handling. Accept its findings exit only for fully accounted declaration notices.
    unmatched_exit = (
        native == FINDINGS_EXIT
        and not findings
        and advisory["information", "unmatchedSuppression"] > 0
        and not result.get("tool_messages")
        and not result.get("unexplained_advice")
    )
    dependency_exit = (native == FINDINGS_EXIT and result.get("dependency_notices", 0) > 0
                       and not result.get("unexplained_advice")
                       and not result.get("tool_messages"))
    if native and not findings and not unmatched_exit and not dependency_exit and not failures:
        failures.append(failure(f"Unexplained Cppcheck exit {native} with {sum(advisory.values())} "
                                "advisories and no active findings", "unexplained_exit"))
    if unmatched_exit and not failures:
        result["native_status_reason"] = "validated unmatched inline declarations"
    if dependency_exit and not findings and not failures:
        result["native_status_reason"] = "validated dependency diagnostics"
    result.update(
        state="failed" if failures else "complete",
        failures=failures,
        counts=dict(counts),
        findings=findings,
        advisories=sum(advisory.values()),
        diagnostics=[
            {
                "severity": kind,
                "id": identifier,
                "count": count,
                "advisory": advisory[kind, identifier],
            }
            for (kind, identifier), count in sorted(identifiers.items())
        ],
        status=2 if failures else int(bool(findings)),
    )
