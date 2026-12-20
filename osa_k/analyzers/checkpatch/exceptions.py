"""Rule-specific comments attached to Checkpatch source locations."""

import fnmatch
import re
from collections import Counter

from .diagnostics import DIAGNOSTIC, capture, source_name
from .layouts import source_layouts
from .sources import source_exceptions

TOTAL = re.compile(
    r"^total: (\d+) errors, (\d+) warnings, (?:(\d+) checks, )?"
    r"\d+ lines checked$",
    re.MULTILINE,
)
SOURCE_DIAGNOSTIC = re.compile(
    r"^(ERROR|WARNING|CHECK):([A-Z][A-Z0-9_]*): [^\n]*\n"
    r"#\d+: FILE: ([^\n]+):(\d+):\n((?:[+ ][^\n]*\n)+)",
    re.MULTILINE,
)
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


def effective_totals(text):
    """Replace native conclusions with per-input totals after policy application."""
    lines = []
    counts = Counter()
    exempt = 0
    boilerplate = {
        "NOTE: For some of the reported defects, checkpatch may be able to",
        "      mechanically convert to the typical style using --fix or --fix-inplace.",
    }
    for line in text.splitlines(keepends=True):
        value = line.rstrip("\n")
        if TOTAL.fullmatch(value):
            lines.append(line.replace("total: ", "total (before exemptions): ", 1))
            lines.append(
                f"total (after policy): {counts['ERROR']} errors, "
                f"{counts['WARNING']} warnings, {counts['CHECK']} checks; "
                f"{exempt} exempt diagnostics\n"
            )
            counts.clear()
            exempt = 0
        elif value in boilerplate or re.fullmatch(
            r".+ has (?:style problems, please review|no obvious style problems "
            r"and is ready for submission)\.",
            value,
        ):
            continue
        else:
            match = re.match(r"^(ERROR|WARNING|CHECK):", value)
            if match:
                counts[match[1]] += 1
            exempt += value.startswith("EXEMPT:")
            lines.append(line)
    return "".join(lines)


def total_counts(summaries):
    totals = Counter()
    for errors, warnings, checks in summaries:
        totals.update(ERROR=int(errors), WARNING=int(warnings), CHECK=int(checks or 0))
    return +totals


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


def apply_exceptions(report, root, sources, policy, ledger, revision=None):
    """Use one verified match decision for the native annotation and JSON."""
    text = report.decode("utf-8", errors="surrogateescape")
    exempt = Counter()
    matches = {}
    entries, layouts, symbols = index_exceptions(sources, policy, ledger, revision)

    def annotate(match):
        name = source_name(root, sources, match[3])
        line = int(match[4])
        # A caret marks a report column, not an unchanged source line.
        quoted = [row[1:] for row in match[5].splitlines() if not re.fullmatch(r" [ \t]*\^+", row)]
        start = line - len(quoted) if match[2] in PREVIOUS_CONTEXT else line - 1
        if name not in sources or start < 0 or not quoted:
            return match[0]
        rows = sources[name].split("\n")
        if rows[start : start + len(quoted)] != quoted:
            return match[0]
        keys = [key for key, entry in entries[name].items()
                if entry["rule"] == match[2] and (
                    entry["line"] <= line <= entry["end_line"] or
                    match[2] == "PREFER_FALLTHROUGH" and
                    entry["comment_line"] <= line <= entry.get("comment_end_line", entry["comment_line"]))]
        word = re.match(r"\w+:CAMELCASE: Avoid CamelCase: <([a-zA-Z_]\w*)>\n", match[0])
        if word and re.search(rf"\b{word[1]}\b", "\n".join(quoted)):
            keys.extend(symbols.get(word[1], ()))
        keys.extend(layouts.get((name, match[2], line), ()))
        following = following_context(match[2], rows, line)
        keys.extend(layout_matches(match[2], name, quoted, policy, following))
        if not keys:
            return match[0]
        matches[match.start()] = keys
        exempt[match[2]] += 1
        entry = ledger.declarations[keys[0]]
        target = "policy layout" if entry["scope"] == "layout" else f"{entry['scope']} {entry['target']}"
        return "EXEMPT" + match[0][len(match[1]) :] + f"  Reason ({target}): {entry['reason']}\n"

    selected = SOURCE_DIAGNOSTIC.sub(annotate, text)
    capture(ledger, text, root, sources, matches, revision)
    selected = effective_totals(selected)
    counts = Counter(DIAGNOSTIC.findall(text))
    summaries = TOTAL.findall(text)
    # Missing/malformed summaries, unknown diagnostics and partial reports cannot
    # turn a failing tool invocation into success. Stderr is checked by the caller.
    accounted = bool(
        exempt and summaries and counts == total_counts(summaries) and sum(counts.values()) == sum(exempt.values())
    )
    return selected.encode("utf-8", errors="surrogateescape"), exempt, accounted
