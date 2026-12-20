"""Resolve reviewed callback contracts without suppressing diagnostic output."""

import fnmatch
import re
from collections import Counter

from osa_k.analyzers.c_tokens import TOKEN

IDENTIFIER = r"[A-Za-z_]\w*"
NOTE = re.compile(r"^(.+?):(\d+)(?::\d+)?: note: You might need to cast the function pointer here$")


def source_code(source):
    """Preserve positions; strings and directives cannot manufacture registrations."""
    def mask(match):
        fill = " " if match[0].startswith(("/*", "//")) else "@"
        return re.sub(r"[^\n]", fill, match[0])

    code = TOKEN.sub(mask, source)
    rows = []
    continued = False
    for row in code.splitlines(keepends=True):
        directive = continued or row.lstrip().startswith("#")
        continued = directive and row.rstrip().endswith("\\")
        rows.append(re.sub(r"[^\n]", " ", row) if directive else row)
    return "".join(rows)


def macro_arguments(code, start):
    """Read a balanced invocation; unsupported or incomplete syntax grants nothing."""
    stack, arguments, position = [")"], [], start
    pairs = {"(": ")", "[": "]", "{": "}"}
    for index in range(start, len(code)):
        char = code[index]
        if char in pairs:
            stack.append(pairs[char])
        elif char in ")]}":
            if char != stack.pop():
                return None
            if not stack:
                return [*arguments, code[position:index].strip()], index
        elif char == "," and len(stack) == 1:
            arguments.append(code[position:index].strip())
            position = index + 1
    return None


def registered_functions(code, pattern):
    registrations = {}
    containers = []
    for macro in pattern["registration_containers"]:
        for match in re.finditer(r"\b" + re.escape(macro) + r"\s*\(", code):
            invocation = macro_arguments(code, match.end())
            if invocation is not None:
                containers.append((match.start(), invocation[1]))
    for registration in pattern["registrations"]:
        for match in re.finditer(r"\b" + re.escape(registration["macro"]) + r"\s*\(", code):
            invocation = macro_arguments(code, match.end())
            if invocation is None:
                continue
            arguments, end = invocation
            if len(arguments) != registration["arity"]:
                continue
            for slot in registration["callback_arguments"]:
                function = arguments[slot - 1]
                if not re.fullmatch(IDENTIFIER, function):
                    continue
                registrations.setdefault(function, []).append({
                    "macro": registration["macro"], "argument": slot,
                    "line": code.count("\n", 0, match.start()) + 1,
                    "end_line": code.count("\n", 0, end) + 1,
                    # Nested expansion locations can point to the table macro.
                    "expansion_lines": [code.count("\n", 0, start) + 1
                                        for start, stop in containers
                                        if start < match.start() and end < stop],
                })
    return registrations


def source_rules(source, name, pattern):
    """Bind a single mutable parameter to a registered function in the same file."""
    code = source_code(source)
    registrations = registered_functions(code, pattern)
    parameter_type = r"\s+".join(re.escape(word) for word in pattern["parameter_type"][:-1].split())
    definition = re.compile(
        r"\b" + re.escape(pattern["return_type"]) + r"\s+(?P<function>" + IDENTIFIER +
        r")\s*\(\s*" + parameter_type + r"\s*\*\s*(?P<parameter>" + IDENTIFIER +
        r")\s*\)\s*\{")
    definitions = list(definition.finditer(code))
    counts = Counter(match["function"] for match in definitions)
    result = []
    for match in definitions:
        function = match["function"]
        if counts[function] != 1 or function not in registrations:
            continue
        result.append({
            "id": pattern["id"], "file": name,
            "line": code.count("\n", 0, match.start("parameter")) + 1,
            "function": function, "parameter": match["parameter"],
            "registrations": registrations[function], "pattern": pattern["name"],
            "reason": pattern["reason"],
        })
    return result


def callback_advice(root, sources, policy, profile):
    result = []
    for path in sorted(set(sources)):
        if not path.is_relative_to(root):
            continue
        name = path.relative_to(root).as_posix()
        patterns = [pattern for pattern in policy["callback_patterns"]
                    if profile in pattern["profiles"]
                    and fnmatch.fnmatchcase(name, pattern["file"])]
        if patterns:
            source = path.read_text(errors="surrogateescape")
            for pattern in patterns:
                result.extend(source_rules(source, name, pattern))
    return result


def matches_callback(root, rule, name, location, message, note):
    """Require native evidence of the registered use, not only raw-source membership."""
    parameter, function = rule["parameter"], rule["function"]
    expected = (f"Parameter '{parameter}' can be declared as pointer to const. However it seems "
                f"that '{function}' is a callback function, if '{parameter}' is declared with "
                "const you might also need to cast function pointer(s). [constParameterCallback]")
    if rule["file"] != name or rule["line"] != location or message != expected:
        return False
    match = NOTE.fullmatch(note)
    if not match or (root / match[1]).resolve() != root / rule["file"]:
        return False
    return any(item["line"] <= int(match[2]) <= item["end_line"] or
               int(match[2]) in item["expansion_lines"]
               for item in rule["registrations"])
