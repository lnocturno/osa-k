"""Recognize complete version guards and calls ending in a format literal."""

import fnmatch
import re

from osa_k.analyzers.c_tokens import TOKEN

IDENT = r"[a-zA-Z_]\w*"
NUMBER = r"(?:0[xX][a-fA-F0-9]+|0|[1-9][0-9]*)"
STRING = r'"(?:[^"\\]|\\.)*"'
LOG = re.compile(rf'\s*({IDENT})\(\s*((?:{STRING}\s*)+)(?:,|\);)\s*')
LEX = re.compile(rf"{IDENT}|{NUMBER}|&&|\|\||>>|[=!<>]=|\S")


class Guard:
    """Consume one guard expression in source order without recursive descent."""

    def __init__(self, expression):
        self.tokens = LEX.findall(expression)[::-1]

    def consume(self, value):
        if self.tokens and self.tokens[-1] == value:
            self.tokens.pop()
            return True
        return False

    def integer(self):
        return bool(self.tokens and re.fullmatch(NUMBER, self.tokens.pop()))

    def constructor(self, code, shifted):
        if not self.consume(code["constructor"]) or not self.consume("("):
            return False
        for index in range(code["arity"]):
            if (index and not self.consume(",")) or not self.integer():
                return False
        return self.consume(")") and (not shifted or self.consume(">>") and self.consume("8"))

    def comparison(self, codes, integers):
        if not self.tokens:
            return False
        name = self.tokens.pop()
        if self.consume("-") and not self.consume("0"):
            return False
        shifted = self.consume(">>")
        if shifted and (name not in codes or not self.consume("8")):
            return False
        if not self.tokens or self.tokens.pop() not in ("==", "!=", "<", ">", "<=", ">="):
            return False
        if name in codes:
            return self.constructor(codes[name], shifted)
        return name in integers and self.integer()

    def negation(self):
        negate = False
        while self.consume("!"):
            negate = True
        return negate

    def defined_operand(self):
        parens = self.consume("(")
        if not self.tokens or not re.fullmatch(IDENT, self.tokens.pop()):
            return False
        return not parens or self.consume(")")


def version_guard(expression, rule):
    """Parse Boolean combinations of declared comparisons and defined guards."""
    codes = {item["name"]: item for item in rule["codes"]}
    guard = Guard(expression)
    depth = comparisons = 0
    while guard.tokens:
        negate = guard.negation()
        if guard.consume("("):
            depth += 1
            continue
        if guard.consume("defined"):
            if not guard.defined_operand():
                return False
        elif negate or not guard.comparison(codes, rule["integers"]):
            return False
        else:
            comparisons += 1
        while guard.consume(")"):
            depth -= 1
        if depth < 0:
            return False
        if not guard.tokens:
            return depth == 0 and comparisons > 0
        if not (guard.consume("&&") or guard.consume("||")):
            return False
    return False


def logical_lines(lines):
    logical, spans = [], []
    for line, text in enumerate(lines, 1):
        if line == 1 or not lines[line - 2].endswith("\\"):
            logical.append("")
            spans.append([])
        logical[-1] += text.removesuffix("\\")
        spans[-1].append(line)
    masked = TOKEN.sub(lambda m: re.sub(r"[^\n]", " " if m[0].startswith("/") else "@", m[0]),
                       "\n".join(logical)).split("\n")
    for group, text in zip(spans, masked, strict=True):
        if any("\0" in lines[line - 1] for line in group) or lines[group[-1] - 1].endswith("\\"):
            continue
        yield group, text


def logging_layouts(raw, text, line, name, policy):
    limit = policy["max_line_length"]
    if len(raw.expandtabs(8)) <= limit or not (call := LOG.fullmatch(raw)):
        return
    prefix = raw[:call.start(2)]
    if len(prefix.expandtabs(8)) > limit or not text.startswith(prefix):
        return
    for index, item in enumerate(policy["logging_calls"]):
        if call[1] in item["names"] and fnmatch.fnmatchcase(name, item["file_glob"]):
            yield ("LONG_LINE_STRING", line), f"logging_calls/{index}"


def source_layouts(source, name, policy):
    """Splice lines before masking comments. Reject gaps in patch context."""
    guards = policy.get("version_comparisons", [])
    calls = policy.get("logging_calls", [])
    if not guards and not calls:
        return
    lines = source.split("\n")
    for group, text in logical_lines(lines):
        directive = re.fullmatch(r"\s*#\s*(?:if|elif)\b(.*)", text)
        if directive:
            for index, rule in enumerate(guards):
                if version_guard(directive[1], rule):
                    for line in group:
                        yield ("CONSTANT_COMPARISON", line), f"version_comparisons/{index}"
        if not calls or len(group) != 1:
            continue
        yield from logging_layouts(lines[group[0] - 1], text, group[0], name, policy)
