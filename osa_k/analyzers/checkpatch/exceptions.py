"""Rule-specific comments attached to Checkpatch source locations."""

import fnmatch
import re

from .native import details
from .layouts import source_layouts
from .sources import source_exceptions

# These rules print the previous line before the location being diagnosed.
PREVIOUS_CONTEXT = {"PARENTHESIS_ALIGNMENT", "LINE_SPACING"}


def layout_matches(rule, name, quoted, policy, following=""):
    """Apply reviewed table and declaration forms after source-context verification."""
    if rule == "PARENTHESIS_ALIGNMENT" and len(quoted) == 2:
        opening = re.fullmatch(r"([ \t]*)([A-Za-z_]\w*)\([^\n]*,", quoted[0])
        indentation = quoted[1].removesuffix(quoted[1].lstrip(" \t"))
        if not opening or len(indentation.expandtabs(8)) != len(opening[1].expandtabs(8)) + 8:
            return
        for index, item in enumerate(policy["macro_body_layouts"]):
            if (
                item["macro"] == opening[2]
                and fnmatch.fnmatchcase(name, item["file_glob"])
                and re.fullmatch(item["first_entry_pattern"], quoted[1].lstrip())
            ):
                yield f"macro_body_layouts/{index}"
    if rule in {"LONG_LINE", "LONG_LINE_COMMENT"} and len(quoted) == 1:
        if len(quoted[0].expandtabs(8)) <= policy["max_line_length"]:
            return
        normalized = re.sub(r"[ \t]+", " ", quoted[0].strip())
    elif (
        rule in {"AVOID_EXTERNS", "FUNCTION_ARGUMENTS"}
        and len(quoted) == 1
        and re.fullmatch(r"[A-Za-z_]\w*", quoted[0])
        and following
    ):
        # Checkpatch mistakes the visibility annotation for a return type. Bind
        # the exception to the complete generator starting on the immediately next line;
        # missing patch context and ordinary declarations must still fail.
        normalized = quoted[0] + " " + re.sub(r"[ \t]+", " ", following.strip())
    else:
        return
    for index, item in enumerate(policy["line_layouts"]):
        if (
            rule == item["rule"]
            and fnmatch.fnmatchcase(name, item["file_glob"])
            and re.fullmatch(item["source_pattern"], normalized)
        ):
            yield f"line_layouts/{index}"


def declare_layouts(ledger, policy):
    for group, rule in (("line_layouts", None), ("macro_body_layouts", "PARENTHESIS_ALIGNMENT"),
                        ("version_comparisons", "CONSTANT_COMPARISON"), ("logging_calls", "LONG_LINE_STRING")):
        for index, item in enumerate(policy.get(group, ())):
            ledger.declare(f"{group}/{index}", dict(item, scope="layout",
                                                   rule=item.get("rule", rule)))


def index_exceptions(sources, policy, ledger, revision):
    entries = {}
    layouts = {}
    symbols = {}
    for name, source in sources.items():
        entries[name] = {}
        for (rule, line), key in source_layouts(source, name, policy):
            layouts.setdefault((name, rule, line), []).append(key)
        for entry in source_exceptions(source, name):
            key = ledger.source(entry, revision)
            if "symbol" in entry:
                symbols.setdefault(entry["symbol"], []).append(key)
            else:
                entries[name][key] = entry
    return entries, layouts, symbols


def following_context(rule, rows, line):
    following_rows = []
    if rule in {"AVOID_EXTERNS", "FUNCTION_ARGUMENTS"}:
        for row in rows[line:]:
            if not row.strip():
                break
            following_rows.append(row)
            if ";" in row or "\0" in row:
                break
    return " ".join(following_rows)


def matches_for(item, sources, policy, index):
    name, line, rule = item["file"], item["line"], item["rule"]
    if name not in sources or not line:
        return []
    quoted = []
    for row in item["context"]:
        if not row.startswith(("+", " ")):
            break
        if not re.fullmatch(r" [ \t]*\^+", row):
            quoted.append(row[1:])
    start = line - len(quoted) if rule in PREVIOUS_CONTEXT else line - 1
    rows = sources[name].split("\n")
    if not quoted or start < 0 or rows[start:start + len(quoted)] != quoted:
        return []
    entries, layouts, symbols = index
    keys = [key for key, entry in entries[name].items()
            if entry["rule"] == rule and (
                entry["line"] <= line <= entry["end_line"] or
                rule == "PREFER_FALLTHROUGH" and
                entry["comment_line"] <= line <= entry.get("comment_end_line", entry["comment_line"]))]
    word = re.fullmatch(r"Avoid CamelCase: <([a-zA-Z_]\w*)>", item["message"])
    if rule == "CAMELCASE" and word and re.search(rf"\b{word[1]}\b", "\n".join(quoted)):
        keys.extend(symbols.get(word[1], ()))
    keys.extend(layouts.get((name, rule, line), ()))
    keys.extend(layout_matches(rule, name, quoted, policy, following_context(rule, rows, line)))
    return keys


def record(inputs, root, sources, policy, ledger, revision, index):
    """Keep the original diagnostic and every matching policy declaration."""
    groups = []
    for entry in inputs:
        rows = []
        for event in entry.diagnostics:
            item = details(event, root)
            keys = matches_for(item, sources, policy, index) if index is not None else []
            rows.append(ledger.add(**item, matches=keys, revision=revision))
        groups.append(rows)
    return groups
