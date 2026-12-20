"""Identify complete standalone macro errors without claiming body coverage."""

import hashlib
import re
from pathlib import Path

from .source import macros

ERROR_LOCATION = re.compile(r"\s*=\s*error in (.+); set verbose_parsing for more info")


class AmbiguousDefinition(ValueError):
    """The native excerpt cannot identify a single macro definition."""


def prefix_is_context(lines, item, prefix):
    """Native error excerpts start on the preceding completed token's line."""
    start = item["start"] - 1 - len(prefix)
    if start < 0 or prefix != [" ".join(line.split())
                              for line in lines[start:item["start"] - 1]]:
        return False
    text = "\n".join(prefix)
    text = re.sub(r"/\*.*?\*/|//[^\n]*", lambda match: "\n" * match[0].count("\n"),
                  text, flags=re.S)
    code = [(start + index, line.strip()) for index, line in enumerate(text.splitlines())
            if line.strip() and not line.lstrip().startswith("#")]
    if not code:
        return True
    if len(code) != 1:
        return False
    index, line = code[0]
    beginning = index
    while beginning > 0 and lines[beginning - 1].endswith("\\"):
        beginning -= 1
    if beginning < index and re.match(r"\s*#\s*define\s+", lines[beginning]):
        return True
    # A preceding closing brace or prototype is context, not a skipped body.
    return line in {"}", "};"} or (line.endswith(";") and not any(c in line for c in "{}="))


def error_excerpt(lines, start):
    """Consume only the contiguous excerpt following a native error location."""
    end = start
    excerpt = []
    errors = []
    while end < len(lines):
        line = lines[end]
        if line.startswith("badcount:"):
            pass
        elif line.startswith("bad: "):
            excerpt.append(line[5:])
        elif line.startswith("BAD:!!!!! "):
            errors.append(len(excerpt))
            excerpt.append(line[10:])
        else:
            break
        end += 1
    return end, excerpt, errors


def definition_candidates(root, name, excerpt, error):
    def normalize(text):
        return " ".join(text.split())

    normalized = list(map(normalize, excerpt))
    if not (root / name).is_file():
        return []
    source = None
    candidates = []
    for item in macros(root, name):
        definition = item["definition"].splitlines()
        expected = list(map(normalize, definition))
        for start in range(len(excerpt) - len(expected) + 1):
            after = start + len(expected)
            if (not start <= error < after or normalized[start:after] != expected
                    or any(normalized[after:])):
                continue
            exact_context = True
            if start:
                if source is None:
                    source = (root / name).read_text().splitlines()
                if not prefix_is_context(source, item, normalized[:start]):
                    continue
                before = item["start"] - 1
                exact_context = source[before - start:before] == excerpt[:start]
            candidates.append(((definition == excerpt[start:after], exact_context), item))
    return candidates


def macro_definition_error(root, lines, index):
    """Recognize a whole current definition, never an invocation or partial block."""
    if lines[index].strip() not in {
            "parse error", "semantic error storage class specified for macro type decl"}:
        return None
    if index + 1 >= len(lines):
        return None
    location = ERROR_LOCATION.fullmatch(lines[index + 1])
    if not location:
        return None
    path = Path(location[1])
    try:
        name = (root / path).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    end, excerpt, errors = error_excerpt(lines, index + 2)
    if len(errors) != 1:
        return None

    candidates = definition_candidates(root, name, excerpt, errors[0])
    if not candidates:
        return None
    best = max(rank for rank, _ in candidates)
    matches = [item for rank, item in candidates if rank == best]
    if len(matches) != 1:
        positions = ", ".join(str(item["start"]) for item in matches)
        raise AmbiguousDefinition(f"Ambiguous macro definition in {name} at lines {positions}")
    item, = matches
    return end, {"file": name, "name": item["name"], "line": item["start"],
                 "definition_sha256": hashlib.sha256(item["definition"].encode()).hexdigest(),
                 "message": lines[index].strip(), "excerpt": lines[index:end]}
