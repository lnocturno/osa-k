"""Account for every native input and retain frontend failures and limits."""

import re
from pathlib import Path

from .frontend import ERROR_LOCATION, AmbiguousDefinition, error_excerpt, macro_definition_error
from .compat import tool_warning
from .rules import COMPLETE, STARTED

POSITION = re.compile(r":([0-9]+):(?:([0-9]+(?:-[0-9]+)?):)?\s*(.*)")
PYTHON_WARNING = re.compile(r"^(?:<[^>]+>|[^:]+\.py):[0-9]+: [A-Za-z]*Warning:")
# Native spatch can return zero after recovering from frontend errors.
ANALYSIS_FAILURE = re.compile(
    r"^\s*(?:(?:parse|parsing|lexical|semantic|syntax|type|fatal|internal) error\b|"
    r"uncaught exception|Traceback|(?:file )?timeout\b|timed out\b|not_found\b|"
    r"=\s*error in |(?:warning|error)\b|"
    r"An error occurred when attempting to transform some files\.)",
    re.IGNORECASE,
)


def input_names(root, handled):
    names = set()
    for filename in handled:
        relative = Path(filename).relative_to(root).as_posix()
        names.update((filename, relative, "./" + relative))
    return names


def report_location(line, ambiguous):
    position = POSITION.search(line)
    if not position:
        return None
    # Prefer the longest handled path when a numeric field belongs to its name.
    for name in ambiguous:
        if line.startswith(name) and (match := POSITION.match(line, len(name))):
            position = match
            break
    return line, line[:position.start()], *position.groups()


def classify_output(ctx, lines, rule, handled):
    """Keep frontend excerpts together even when policy rejects a limitation."""
    names = input_names(ctx.root, handled)
    ambiguous = sorted((name for name in names if POSITION.search(name)), key=len, reverse=True)
    macro_policy = ctx.rules["macro_definition_errors"]
    failures, limits, notices, reports = [], [], [], []
    index = 0
    while index < len(lines):
        try:
            limitation = macro_definition_error(ctx.root, lines, index) if macro_policy["enabled"] else None
        except AmbiguousDefinition as error:
            failures.append(str(error))
            limitation = None
        if limitation and ctx.scope.includes(ctx.root / limitation[1]["file"]):
            index, item = limitation
            limits.append(dict(item, reason=macro_policy["reason"]))
            continue
        line = lines[index]
        if ERROR_LOCATION.fullmatch(line):
            failures.append(line)
            index, _, _ = error_excerpt(lines, index + 1)
            continue
        if PYTHON_WARNING.match(line):
            reason = tool_warning(rule, line, ctx.sources.input_sha256.get(f"rule/{rule}"))
            if reason:
                notices.append(dict(message=line, reason=reason))
            else:
                failures.append(line)
        elif not line.startswith("HANDLING: "):
            report = report_location(line, ambiguous)
            # Only a known input can disambiguate a failure keyword such as error.c.
            if ANALYSIS_FAILURE.search(line) and not (report and report[1] in names):
                failures.append(line)
            elif report:
                reports.append(report)
        index += 1
    return failures, limits, notices, reports


def coverage(ctx, output, group, native_status, rule):
    # Native records end at LF. Other separators can be part of a diagnostic.
    lines = output.read_text(errors="replace", newline="").replace("\r\n", "\n").split("\n")
    expected = {str((ctx.root / name).resolve()) for name in group.read_text().split("\n") if name}
    handled = {
        str((ctx.root / line.removeprefix("HANDLING: ")).resolve())
        for line in lines
        if line.startswith("HANDLING: ")
    }
    handled.intersection_update(expected)
    failures, limits, notices, reports = classify_output(ctx, lines, rule, handled)
    if STARTED not in lines:
        failures.append("rule initialization did not complete")
    if COMPLETE not in lines:
        failures.append("rule finalization did not complete")
    missing = sorted(expected - handled)
    failures.extend(f"no native handling record for {name}" for name in missing)
    return {
        "native_status": native_status,
        "handled": sorted(handled),
        "missing": missing,
        "failures": failures,
        "coverage_limits": limits,
        "tool_warnings": notices,
        "reports": reports,
        "complete": not failures and not native_status,
    }
