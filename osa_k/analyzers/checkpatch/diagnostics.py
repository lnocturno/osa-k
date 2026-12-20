"""Capture each native diagnostic, including untyped and patch-level reports."""

from pathlib import Path
import re


DIAGNOSTIC = re.compile(r"^(ERROR|WARNING|CHECK)\b", re.MULTILINE)
HEADER = re.compile(DIAGNOSTIC.pattern + r":?(?:([A-Z][A-Z0-9_]*):)?[ \t]*(.*)", re.MULTILINE)
LOCATION = re.compile(r"#\d+: FILE: (.+):(\d+):")


def source_name(root, sources, path):
    path = Path(path)
    if path.is_absolute():
        try:
            path = path.relative_to(root)
        except ValueError:
            return None
    if path.as_posix() not in sources:
        try:
            local = path.resolve().relative_to(root).as_posix()
            if local in sources:
                return local
        except ValueError:
            pass
    return None if ".." in path.parts else path.as_posix()


def capture(ledger, text, root, sources, matches, revision):
    for header in HEADER.finditer(text):
        start = header.start()
        severity, rule, message = header.groups()
        offset = text.find("\n", start)
        context = []
        name = number = None
        while offset >= 0:
            end = text.find("\n", offset + 1)
            line = text[offset + 1:end if end >= 0 else None]
            if not line or line.startswith("total: ") or HEADER.match(line):
                break
            if not context and (location := LOCATION.fullmatch(line)):
                name = source_name(root, sources, location[1])
                number = int(location[2])
            else:
                context.append(line)
            offset = end
        ledger.add(severity=severity.lower(), rule=rule, file=name, line=number,
                   message=message, context=context, matches=matches.get(start, []), revision=revision)
