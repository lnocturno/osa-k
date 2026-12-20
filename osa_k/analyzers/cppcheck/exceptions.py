"""Inventory native Cppcheck comments; diagnostic matching belongs to Cppcheck."""

from pathlib import Path
import re
import xml.etree.ElementTree as ET

from osa_k.analyzers.c_tokens import TOKEN, physical_lines, rationale

FRONTEND_IDS = {
    "noValidConfiguration", "internalAstError", "syntaxError", "unknownMacro",
    "preprocessorErrorDirective", "internalError", "cppcheckError",
    "directiveAsMacroParameter", "toomanyconfigs",
}
PROTECTED_IDS = FRONTEND_IDS | {
    "checkersReport", "unmatchedSuppression", "missingInclude", "missingIncludeSystem",
}
MARKER = re.compile(r"/\* cppcheck-suppress(-begin|-end|-file|-macro)? "
                    r"([a-zA-Z][a-zA-Z0-9]*)(?: symbolName=([a-zA-Z_]\w*))?"
                    r"(?: ; ([^\n]*?))? \*/")
DEFINE = re.compile(r"\s*#\s*define\s+([a-zA-Z_]\w*)\b")


def markers(source, name, lines):
    for token in TOKEN.finditer(source):
        if not token[0].startswith(("/*", "//")) or "cppcheck-suppress" not in token[0]:
            continue
        line = source.count("\n", 0, token.start()) + 1
        marker = MARKER.fullmatch(token[0])
        if (not marker or lines[line - 1].strip() != token[0]
                or (line > 1 and lines[line - 2].rstrip().endswith("\\"))):
            raise ValueError(f"{name}:{line}: expected a standalone "
                             "/* cppcheck-suppress[-begin|-end|-file|-macro] ID "
                             "[symbolName=NAME] ; reason */ comment")
        suffix, rule, symbol, inline_reason = marker.groups()
        if rule in PROTECTED_IDS:
            raise ValueError(f"{name}:{line}: cannot suppress analysis integrity diagnostic {rule}")
        yield line, suffix, rule, symbol, inline_reason


def close_block(opened, key, name, line):
    if key not in opened:
        raise ValueError(f"{name}:{line}: unmatched suppression end")
    entry = opened.pop(key)
    if line <= entry["line"]:
        raise ValueError(f"{name}:{line}: empty suppression block")
    entry["end_line"] = line - 1
    entry["end_comment_line"] = line


def set_extent(entry, lines, code, target):
    scope, name, line = entry["scope"], entry["file"], entry["comment_line"]
    if scope == "file":
        if any(row.strip() for row in code[:line - 1]):
            raise ValueError(f"{name}:{line}: file suppression must precede all code")
        entry.update(line=1, end_line=len(lines), target=name)
    elif scope == "macro":
        macro = DEFINE.match(code[target])
        if not macro:
            raise ValueError(f"{name}:{line}: macro suppression must precede #define")
        end = target
        while lines[end].rstrip().endswith("\\"):
            end += 1
            if end >= len(lines):
                raise ValueError(f"{name}:{line}: incomplete annotated macro")
        entry.update(end_line=end + 1, target=f"expansions of {macro[1]}")


def source_exceptions(source, name):
    """Validate the supported native subset without emulating native matching."""
    lines = physical_lines(source)
    code = physical_lines(TOKEN.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), source))
    result, opened = [], {}
    for line, suffix, rule, symbol, inline_reason in markers(source, name, lines):
        key = rule, symbol
        if suffix == "-end":
            close_block(opened, key, name, line)
            continue
        reason = rationale(lines, name, line, inline_reason)
        target = next((i for i in range(line, len(code)) if code[i].strip()), None)
        if target is None:
            raise ValueError(f"{name}:{line}: suppression has no following source code")
        scope = {None: "line", "-begin": "block", "-file": "file", "-macro": "macro"}[suffix]
        entry = {"file": name, "comment_line": line, "line": target + 1,
                 "end_line": target + 1, "scope": scope, "target": f"{name}:{target + 1}",
                 "rule": rule, "symbol": symbol, "reason": reason,
                 "source": lines[target].strip()}
        set_extent(entry, lines, code, target)
        if scope == "block":
            if key in opened:
                raise ValueError(f"{name}:{line}: duplicate open suppression block")
            opened[key] = entry
        if symbol:
            entry["target"] += f" / symbolName={symbol}"
        result.append(entry)
    if opened:
        entry = next(iter(opened.values()))
        raise ValueError(f"{name}:{entry['comment_line']}: unterminated suppression block")
    return result


def inventory(resolved, *, sources=()):
    """List source declarations, not suppression hits or configured input coverage."""
    root, policy, scope = resolved.root, resolved.rules, resolved.scope

    # Include new source/header files: an explicit input or an included header can
    # be analyzed before it is staged. Third-party submodules remain opt-in.
    names = scope.source_names(untracked=True)
    if scope.submodules:
        names.extend(path.relative_to(root).as_posix() for path in scope.tracked())
    # A compilation export can select generated files ignored by Git.
    explicit = {path.relative_to(root).as_posix() for path in sources}
    model_names = {Path(path).relative_to(root).as_posix() for path in resolved.models}
    result = []
    for name in sorted(set(names) | model_names | explicit):
        path = root / name
        if name not in explicit and path.suffix not in policy["source_suffixes"]:
            continue
        if not path.is_file():
            continue
        for entry in source_exceptions(path.read_text(errors="surrogateescape"), name):
            entry["selected_by_policy"] = name in explicit or scope.includes(path)
            entry["model"] = name in model_names
            result.append(entry)
    return result


def validate_ids(entries, errorlist):
    """An unmatched annotation must not turn an unknown diagnostic ID into success."""
    try:
        document = ET.fromstring(errorlist)
    except ET.ParseError as error:
        raise ValueError(f"Invalid Cppcheck diagnostic catalogue: {error}") from error
    ids = {item.get("id") for item in document.findall("errors/error") if item.get("id")}
    if document.tag != "results" or not ids:
        raise ValueError("Cppcheck diagnostic catalogue is empty or incomplete")
    unknown = sorted({entry["rule"] for entry in entries} - ids)
    if unknown:
        raise ValueError("Unknown inline Cppcheck diagnostic IDs: " + ", ".join(unknown))


def unmatched_advice(entries, policy):
    """Allow notices only at inventoried declarations whose IDs were validated."""
    setting = policy["unmatched_inline_advice"]
    if not setting["enabled"]:
        return []
    return [{"id": "unmatchedSuppression", "file": entry["file"], "line": line,
             "unmatched_id": entry["rule"], "reason": setting["reason"]}
            for entry in entries for line in sorted({entry["comment_line"], entry["line"]})]
