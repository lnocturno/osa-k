"""Match C strings, character literals and comments for source-bound exceptions."""

import re

TOKEN = re.compile(
    r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|'
    r"/\*.*?(?:\*/|\Z)|//(?:\\\n|[^\n])*",
    re.DOTALL,
)


def physical_lines(source):
    """Match LF-based token offsets without treating C whitespace as line breaks."""
    return source.removesuffix("\n").split("\n") if source else []


def rationale(lines, name, line, inline):
    """Bind a group of adjacent markers to one standalone block of prose."""
    if inline is not None:
        if inline.strip():
            return inline.strip()
    else:
        end = line - 2
        while end >= 0 and re.fullmatch(
                r"/\* (?:(?:cppcheck|checkpatch|csa|coccinelle)-suppress(?:-macro|-begin|-file)?|"
                r"checkpatch-suppress-symbol) [^;]* \*/",
                lines[end].strip()):
            end -= 1
        if end >= 0 and (single := re.fullmatch(r"/\* (.+) \*/", lines[end].strip())):
            body = single[1].strip()
            if body and not any(token in body for token in ("/*", "*/", "\0", "-suppress", "NOLINT")):
                return body
        if end >= 2 and lines[end].strip() == "*/":
            start = end - 1
            while start >= 0 and lines[start].strip().startswith("*"):
                start -= 1
            if start >= 0 and lines[start].strip() == "/*":
                body = " ".join(row.strip()[1:].strip() for row in lines[start + 1:end]).strip()
                if body and not any(token in body for token in ("/*", "*/", "\0", "-suppress", "NOLINT")):
                    return body
    raise ValueError(f"{name}:{line}: suppression requires a reason in the marker or adjacent block")
