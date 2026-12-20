"""Write native XML fixtures from compact diagnostic examples."""

import re
import sys
import xml.etree.ElementTree as ET


def example(text):
    root = ET.Element("results", version="2")
    ET.SubElement(root, "cppcheck", version="2.22")
    errors = ET.SubElement(root, "errors")
    extra = []
    for line in text.splitlines():
        match = re.fullmatch(r"(.+?):(\d+)(?::(\d+))?: (\w+): (.*)", line)
        if not match:
            extra.append(line)
            continue
        name, number, column, kind, message = match.groups()
        location = dict(file=name, line=number)
        if column:
            location["column"] = column
        if kind == "note":
            ET.SubElement(errors[-1], "location", **location, info=message)
            continue
        tag = re.search(r" \[([\w-]+)\]$", message)
        row = ET.SubElement(errors, "error", id=tag[1] if tag else "unclassified", severity=kind,
                            msg=message[:tag.start()] if tag else message)
        if name != "nofile":
            ET.SubElement(row, "location", **location)
    return ET.tostring(root, encoding="unicode"), extra


def emit(text=""):
    xml, extra = example(text)
    for line in extra:
        print(line)
    print(xml, file=sys.stderr)


def classify(ctx, text, rules=(), *, coverage_groups=None, result=None):
    from osa_k.analyzers.cppcheck.diagnostics import diagnostics, read_xml

    xml, extra = example(text)
    if result is not None and extra:
        result["tool_messages"] = extra
    return diagnostics(ctx, read_xml(xml), rules, coverage_groups=coverage_groups, result=result)
