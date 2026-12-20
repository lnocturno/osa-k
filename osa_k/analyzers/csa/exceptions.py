"""Source-bound CSA checker exceptions; never filter frontend or execution failures."""

import re
from pathlib import Path

from osa_k.analyzers.c_tokens import TOKEN
from osa_k.analyzers.suppressions import bind_suppressions, source_inventory

MARKER = re.compile(r"/\* csa-suppress(-file|-macro|-begin|-end)? "
                    r"([A-Za-z][A-Za-z0-9_.]*)(?: ; ([^\n]*?))? \*/")


def markers(source, name, lines):
    for token in TOKEN.finditer(source):
        if not token[0].startswith(("/*", "//")):
            continue
        line = source.count("\n", 0, token.start()) + 1
        if "csa-suppress" not in token[0]:
            continue
        match = MARKER.fullmatch(token[0])
        if (not match or lines[line - 1].strip() != token[0]
                or (line > 1 and lines[line - 2].rstrip().endswith("\\"))):
            raise ValueError(f"{name}:{line}: expected a standalone "
                             "csa-suppress[-file|-macro|-begin|-end] RULE ; reason")
        yield line, *match.groups()


def source_exceptions(source, name):
    return bind_suppressions(source, name, markers)


def inventory(resolved, *, sources=(), enabled=None):
    entries = source_inventory(resolved, source_exceptions, sources=sources)
    for entry in entries:
        if enabled is not None and entry["rule"] not in enabled:
            raise ValueError(
                f"{entry['file']}:{entry['comment_line']}: "
                f"unknown or disabled CSA checker {entry['rule']}"
            )
    return entries


def active_calls(diagnostic, files, directory):
    """Keep only calls still active at the fault, using native plist frame depths.

    A declaration on a caller must not suppress a later, unrelated statement
    merely because the earlier call appears somewhere in the path history.
    Missing frame information deliberately leaves only the endpoint match.
    """
    calls = {}
    previous = None
    for event in diagnostic.get("path", []):
        if event.get("kind") != "event":
            continue
        depth = event.get("depth")
        location = event.get("location")
        if not isinstance(depth, int) or depth < 0 or not location:
            return []
        calls = {level: value for level, value in calls.items() if level < depth}
        if previous and depth == previous[0] + 1:
            calls[previous[0]] = previous[1]
        previous = depth, location
    return [dict(file=str((directory / files[location["file"]]).resolve()),
                 line=location["line"], column=location["col"])
            for _, location in sorted(calls.items())]


def matching_exceptions(entries, finding, root):
    """Preserve endpoint and caller precedence, counting a declaration once per diagnostic."""
    matches = {}
    for location in [finding, *finding.get("calls", [])]:
        path = Path(location["file"])
        if not path.is_relative_to(root):
            continue
        name = path.relative_to(root).as_posix()
        for entry in entries:
            if (entry["rule"] == finding["checker"] and entry.get("selected_by_policy", True)
                    and entry["file"] == name and entry["line"] <= location["line"] <= entry["end_line"]):
                matches[name, entry["comment_line"]] = entry
    return list(matches.values())
