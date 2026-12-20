"""Inventory native NOLINT comments; never suppress frontend errors in Python."""

from functools import partial
import re

from osa_k.analyzers.c_tokens import TOKEN, physical_lines, rationale
from osa_k.analyzers.suppressions import source_inventory

MARKER = re.compile(r"NOLINT(NEXTLINE|BEGIN|END)?\(([a-z][a-z0-9-]+)\)"
                    r"(?:\s*;\s*(.+))?")
COMPILER_CHECKS = {
    "clang-diagnostic-default-const-init-var-unsafe",
    "clang-diagnostic-gnu-variable-sized-type-not-at-end",
}


def markers(source, name, checks):
    for token in TOKEN.finditer(source):
        if not token[0].startswith(("/*", "//")) or "NOLINT" not in token[0]:
            continue
        line = source.count("\n", 0, token.start()) + 1
        text = token[0][2:-2] if token[0].startswith("/*") else token[0][2:]
        match = MARKER.fullmatch(text.strip())
        if not match:
            raise ValueError(f"{name}:{line}: use NOLINT[ NEXTLINE/BEGIN/END ](CHECK) ; reason")
        kind, rule, reason = match.groups()
        if rule not in {*checks, *COMPILER_CHECKS}:
            raise ValueError(f"{name}:{line}: unknown, disabled or frontend check: {rule}")
        yield line, token[0], kind, rule, reason


def source_exceptions(source, name, checks):
    result, opened = [], {}
    lines = physical_lines(source)
    for line, comment, kind, rule, reason in markers(source, name, checks):
        if kind == "END":
            if rule not in opened or reason:
                raise ValueError(f"{name}:{line}: unmatched or malformed NOLINTEND")
            entry = opened.pop(rule)
            entry.update(end_line=line, end_comment_line=line)
            continue
        reason = rationale(lines, name, line, reason)
        if kind in {"NEXTLINE", "BEGIN"} and lines[line - 1].strip() != comment:
            raise ValueError(f"{name}:{line}: place {kind} on a standalone comment line")
        target = line + (kind == "NEXTLINE")
        if target > len(lines):
            raise ValueError(f"{name}:{line}: no source after NOLINTNEXTLINE")
        entry = dict(file=name, comment_line=line, line=target, end_line=target,
                     rule=rule, reason=reason.strip(), scope="block" if kind == "BEGIN" else
                     "line", target=f"{name}:{target}")
        result.append(entry)
        if kind == "BEGIN":
            if rule in opened:
                raise ValueError(f"{name}:{line}: nested NOLINTBEGIN for the same check")
            opened[rule] = entry
    if opened:
        raise ValueError(f"{name}: unclosed NOLINTBEGIN: {', '.join(opened)}")
    return result


def inventory(resolved, *, sources=()):
    headers = {resolved.root / header["path"] for header in resolved.headers()}
    parse = partial(source_exceptions, checks=resolved.rules["checks"])
    return source_inventory(resolved, parse, sources=sources, headers=headers)
