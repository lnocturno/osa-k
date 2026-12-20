"""Bind standalone suppression markers to C source ranges."""

import re

from .c_tokens import TOKEN, physical_lines, rationale

DEFINE = re.compile(r"\s*#\s*define\s+([A-Za-z_]\w*)\b")


def target_extent(name, lines, code, line, scope):
    target = line
    while target < len(code) and not code[target].strip():
        target += 1
    if scope == "file":
        if any(row.strip() for row in code[:line - 1]):
            raise ValueError(f"{name}:{line}: file suppression must precede source code")
        target, end, label = 0, len(lines), name
    else:
        if target >= len(code):
            raise ValueError(f"{name}:{line}: suppression must precede source code")
        end, label = target + 1, f"{name}:{target + 1}"
        if scope == "macro":
            macro = DEFINE.match(code[target])
            if not macro:
                raise ValueError(f"{name}:{line}: macro suppression must precede #define")
            label = macro[1]
            while lines[end - 1].rstrip().endswith("\\"):
                end += 1
                if end > len(lines):
                    raise ValueError(f"{name}:{line}: incomplete annotated macro")
    return target, end, label


def bind_suppressions(source, name, markers):
    lines = physical_lines(source)
    code = physical_lines(TOKEN.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), source))
    result, opened = [], {}
    for line, suffix, rule, reason in markers(source, name, lines):
        if suffix == "-end":
            if rule not in opened:
                raise ValueError(f"{name}:{line}: unmatched suppression end")
            entry = opened.pop(rule)
            if line <= entry["line"]:
                raise ValueError(f"{name}:{line}: empty suppression block")
            entry.update(end_line=line - 1, end_comment_line=line)
            continue
        reason = rationale(lines, name, line, reason)
        scope = {None: "line", "-file": "file", "-macro": "macro", "-begin": "block"}[suffix]
        target, end, label = target_extent(name, lines, code, line, scope)
        entry = dict(file=name, comment_line=line, line=target + 1, end_line=end,
                     scope=scope, target=label, rule=rule, reason=reason.strip())
        if suffix == "-begin":
            if rule in opened:
                raise ValueError(f"{name}:{line}: duplicate open suppression block")
            opened[rule] = entry
        result.append(entry)
    if opened:
        entry = next(iter(opened.values()))
        raise ValueError(f"{name}:{entry['comment_line']}: unterminated suppression block")
    return result


def source_inventory(resolved, parse, *, sources=(), headers=()):
    """Combine tracked declarations (including opted-in submodules) with actual inputs."""
    scope = resolved.scope
    paths = set(scope.candidates).union(sources, headers)
    entries = []
    for path in sorted(paths, key=lambda path: path.as_posix()):
        name = path.relative_to(resolved.root).as_posix()
        for entry in parse(path.read_text(errors="surrogateescape"), name):
            entry["selected_by_policy"] = path in headers or scope.includes(path)
            entries.append(entry)
    return entries
