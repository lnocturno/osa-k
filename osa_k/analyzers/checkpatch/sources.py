"""Read Checkpatch source text and bind exception comments to declarations."""

import re
import subprocess
from pathlib import Path

from osa_k.analyzers.c_tokens import TOKEN, rationale
from osa_k.analyzers.suppressions import source_inventory

SUPPRESSION = re.compile(
    r"/\* checkpatch-suppress(-begin|-end|-file|-macro|-symbol)? "
    r"([A-Z][A-Z0-9_]*)(?: symbolName=([a-zA-Z_]\w*))?(?: ; ([^\n]*?))? \*/"
)
DEFINE = re.compile(r"[ \t]*#[ \t]*define[ \t]+([A-Za-z_][A-Za-z_0-9]*)\b")


def bind_target(name, lines, code, comments, line, *, scope, rule, reason):
    """Resolve the construct and exact line range covered by a validated marker."""
    target = line
    comment = None
    while target < len(lines) and not code[target].strip():
        if scope == "line" and rule in {"PREFER_FALLTHROUGH", "TYPO_SPELLING"} and target in comments:
            comment = comments[target]
            break
        target += 1
    if target >= len(code) or code[target] == "\0":
        raise ValueError(f"{name}:{line}: Checkpatch comment must precede source code")
    macro = DEFINE.match(code[target]) if scope == "macro" else None
    if scope == "macro" and not macro:
        raise ValueError(f"{name}:{line}: macro suppression must precede #define")
    if rule == "COMPLEX_MACRO" and not macro and scope != "block":
        raise ValueError(f"{name}:{line}: COMPLEX_MACRO comment must precede #define")
    end = target + 1 + (comment.count("\n") if comment else 0)
    if comment and ("\0" in comment or comment.startswith("/*") and not comment.endswith("*/")):
        raise ValueError(f"{name}:{line}: incomplete annotated comment")
    label = f"{name}:{target + 1}"
    while macro and lines[end - 1].rstrip().endswith("\\"):
        end += 1
        if (
            end > len(lines)
            or lines[end - 1] == "\0"
            or (end == len(lines) and not lines[end - 1])
        ):
            raise ValueError(f"{name}:{line}: incomplete annotated macro")
    entry = {
        "file": name,
        "comment_line": line,
        "line": target + 1,
        "end_line": end,
        "scope": "macro" if macro else scope,
        "target": macro[1] if macro else label,
        "rule": rule,
        "reason": reason.strip(),
        "source": lines[target].strip(),
    }
    if macro:
        entry["macro"] = macro[1]
    return entry


def parse_markers(source, name, lines):
    comments, markers = {}, []
    offset = index = 0
    for token in TOKEN.finditer(source):
        if not token[0].startswith(("/*", "//")):
            continue
        index += source.count("\n", offset, token.start())
        offset = token.start()
        if "CHECKPATCH:" not in token[0] and "checkpatch-suppress" not in token[0]:
            comments[index] = token[0]
            continue
        line = index + 1
        last = line + token[0].count("\n")
        marker = SUPPRESSION.fullmatch(re.sub(r"\n[ \t]*\*?(?!/)[ \t]*", " ", token[0]))
        if (
            not marker
            or "\n".join(lines[line - 1:last]).strip() != token[0]
            or (line > 1 and lines[line - 2].rstrip().endswith("\\"))
        ):
            raise ValueError(
                f"{name}:{line}: expected a standalone "
                "checkpatch-suppress[-begin|-end|-file|-macro|-symbol] RULE ; reason comment"
            )
        suffix, rule, symbol, reason = marker.groups()
        if (suffix == "-symbol") != bool(symbol) or symbol and rule != "CAMELCASE":
            raise ValueError(f"{name}:{line}: symbol exceptions require CAMELCASE and symbolName")
        markers.append((line, last, suffix, rule, symbol, reason))
    return comments, markers


def close_block(name, lines, code, opened, line, rule):
    if rule not in opened:
        raise ValueError(f"{name}:{line}: unmatched suppression end")
    entry = opened.pop(rule)
    if line <= entry["line"] or any(
        "\0" in row for row in code[entry["line"] - 1 : line - 1]
    ):
        raise ValueError(f"{name}:{line}: empty or incomplete suppression block")
    if rule == "COMPLEX_MACRO":
        # A block may group related definitions, never adjacent C code.
        continued = False
        for index in range(entry["line"] - 1, line - 1):
            if not continued and code[index].strip() and not DEFINE.match(code[index]):
                raise ValueError(f"{name}:{index + 1}: expected #define in COMPLEX_MACRO block")
            continued = lines[index].rstrip().endswith("\\")
    entry.update(end_line=line - 1, end_comment_line=line)


def file_exception(name, line, lines, code, rule, reason):
    if any(row.strip() for row in code[: line - 1]):
        raise ValueError(
            f"{name}:{line}: checkpatch-suppress-file must be in the file header "
            "before code or preprocessor directives"
        )
    return {
        "file": name,
        "comment_line": line,
        "line": 1,
        "end_line": len(lines) - int(lines[-1] in {"", "\0"}),
        "scope": "file",
        "target": name,
        "rule": rule,
        "reason": reason.strip(),
        "source": "whole file",
    }


def source_exceptions(source, name):
    """Reject malformed markers; strings and unrelated comments are not markers."""
    if "checkpatch-suppress" not in source and "CHECKPATCH:" not in source:
        return []
    lines = source.split("\n")
    code = TOKEN.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), source).split("\n")
    result, opened = [], {}
    comments, markers = parse_markers(source, name, lines)
    for line, last, suffix, rule, symbol, reason in markers:
        if suffix == "-end":
            close_block(name, lines, code, opened, line, rule)
            continue
        reason = rationale(lines, name, line, reason)
        scope = {
            None: "line",
            "-file": "file",
            "-begin": "block",
            "-macro": "macro",
            "-symbol": "symbol",
        }[suffix]
        if scope == "file":
            result.append(file_exception(name, line, lines, code, rule, reason))
            continue
        entry = bind_target(name, lines, code, comments, last, scope=scope, rule=rule, reason=reason)
        entry.update(comment_line=line, comment_end_line=last)
        if symbol:
            if not re.search(rf"\b{symbol}\b", code[entry["line"] - 1]):
                raise ValueError(f"{name}:{line}: annotated source does not use {symbol}")
            entry.update(symbol=symbol, target=symbol)
        if suffix == "-begin":
            if rule in opened:
                raise ValueError(f"{name}:{line}: duplicate open suppression block")
            opened[rule] = entry
        result.append(entry)
    if opened:
        entry = next(iter(opened.values()))
        raise ValueError(f"{name}:{entry['comment_line']}: unterminated suppression block")
    return result


def inventory(resolved):
    return source_inventory(resolved, source_exceptions)


def read_sources(scope, paths, revision=None):
    """Read the analyzed snapshot, never use HEAD for an older commit's policy."""
    root = scope.root

    result = {}
    for path in paths:
        path = Path(path)
        if not scope.includes(path if path.is_absolute() else root / path):
            continue
        name = path.relative_to(root).as_posix() if path.is_absolute() else path.as_posix()
        if revision is None:
            source = (root / name).read_bytes()
        else:
            source = subprocess.check_output(["git", "-C", str(root), "show", f"{revision}:{name}"])
        result[name] = source.decode("utf-8", errors="surrogateescape")
    return result


def patch_sources(patch):
    """Read new-side hunks without borrowing exceptions from another snapshot."""
    result = {}
    name = None
    remaining = 0
    for line in patch.decode("utf-8", errors="surrogateescape").split("\n"):
        if line.startswith("diff --git "):
            name = None
            remaining = 0
        elif line.startswith("+++ b/") and not remaining:
            name = line[6:]
            result.setdefault(name, [])
        elif name and (hunk := re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)):
            start = int(hunk[1])
            remaining = int(hunk[2]) if hunk[2] is not None else 1
            result[name].extend(["\0"] * max(0, start - 1 - len(result[name])))
        elif name and remaining and line.startswith(("+", " ")):
            result[name].append(line[1:])
            remaining -= 1
    # The sentinel makes a truncated macro fail closed rather than reaching EOF
    # as if its last continuation were an empty source line.
    return {name: "\n".join(lines + ["\0"]) for name, lines in result.items()}
