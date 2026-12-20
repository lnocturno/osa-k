"""Source-bound exceptions for one semantic rule, never frontend failures."""

import re

from osa_k.analyzers.c_tokens import TOKEN
from osa_k.analyzers.suppressions import bind_suppressions, source_inventory
from osa_k.kernel_scripts import rules_directory

MARKER = re.compile(r"/\* coccinelle-suppress(-file|-macro|-begin|-end)? "
                    r"([A-Za-z][A-Za-z0-9_-]*)(?: ; ([^\n]*?))? \*/")


def markers(source, name, lines):
    for token in TOKEN.finditer(source):
        if not token[0].startswith(("/*", "//")):
            continue
        line = source.count("\n", 0, token.start()) + 1
        if re.search(r"coccinelle\s*:\s*skip_", token[0]):
            raise ValueError(f"{name}:{line}: native skip annotations hide code from every rule; "
                             "use a rule-specific suppression")
        if "coccinelle-suppress" not in token[0]:
            continue
        match = MARKER.fullmatch(token[0])
        if (not match or lines[line - 1].strip() != token[0]
                or (line > 1 and lines[line - 2].rstrip().endswith("\\"))):
            raise ValueError(f"{name}:{line}: expected a standalone "
                             "coccinelle-suppress[-file|-macro|-begin|-end] RULE ; reason")
        yield line, *match.groups()


def source_exceptions(source, name):
    return bind_suppressions(source, name, markers)


def inventory(resolved):
    return source_inventory(resolved, source_exceptions)


def matching_exceptions(entries, rule, name, line):
    return [entry for entry in entries if entry["rule"] == rule
            and entry["file"] == name and entry["line"] <= line <= entry["end_line"]]


def selected_exceptions(ctx, files, rules):
    # Header findings can come through consumers even in a one-C-file scan.
    # Validate eligible header declarations before running any native rules.
    exception_files = set(files)
    if files:
        exception_files.update(
            path.relative_to(ctx.root).as_posix()
            for path in ctx.scope.tracked()
            if path.suffix == ".h"
        )
    entries = [
        entry
        for name in sorted(exception_files)
        for entry in source_exceptions((ctx.root / name).read_text(), name)
    ]
    directory = rules_directory()
    known = {path.stem for path in directory.rglob("*.cocci")} | {r.stem for r, _ in rules}
    for entry in entries:
        if entry["rule"] not in known:
            raise ValueError(
                f"{entry['file']}:{entry['comment_line']}: unknown Coccinelle rule: {entry['rule']}"
            )
    ids = [rule.stem for rule, _ in rules]
    if len(ids) != len(set(ids)):
        raise ValueError("Coccinelle rule basenames must be unique for source exceptions")
    return entries
