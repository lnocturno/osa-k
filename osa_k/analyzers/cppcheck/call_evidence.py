"""Replay call-context decisions using only the captured build and native evidence."""

from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import PurePosixPath
import re

from osa_k.compilation.command import CompileCommand
from osa_k.integration.scope import Scope
from osa_k.reporting.invocation import regular
from . import gcc_graph
from .call_context import declarations, definitions
from .diagnostics import read_xml
from .inputs import checks_unused
from .policy import validate_context


def check_actions(row, rules, export):
    names = next(p["call_context"] for p in rules["profiles"] if p["name"] == row["profile"])
    expected = [(i, name) for i, name in enumerate(export["sources"])
                if name in names and export["command_targets"][i] == row["target"]]
    if [(a["index"], a["source"]) for a in row["call_context"]["actions"]] != expected:
        raise ValueError("Call context disagrees with exported compiler actions")


def payload(path, digest):
    regular(path)
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError(f"Call context checksum mismatch: {path}")
    return data


def database(directory, run, sources, key):
    if run["compilation"]["origin"] == "shared":
        folder = directory.parents[1] / "compilation"
        regular(folder, folder=True)
        path = folder / "compile_commands.json"
    else:
        path = directory / "artifacts/context-database.json"
    return json.loads(payload(path, sources["input_sha256"][f"database/{key}"]))


def check_inventory(row, names, scope):
    context = row["call_context"]
    actions = context["actions"]
    indices = [action["index"] for action in actions]
    if (not row["verified"] or context["missing"] or context["options"] != gcc_graph.OPTIONS
            or any(type(i) is not int or not 0 <= i < row["total"] for i in indices)
            or indices != sorted(set(indices)) or indices != context["selected"] or indices != context["completed"]
            or any(type(i) is not int for key in ("selected", "completed") for i in context[key])
            or set(indices).intersection(row["selected"] + row["excluded"])
            or {a["source"] for a in actions} != set(names)
            or any(scope.exclusion(scope.root / name) for name in names)):
        raise ValueError("Incomplete or inconsistent call context")


def check_action(action, entries, hashes):
    directory, _, argv = CompileCommand.fields(entries[action["index"]])
    if (action["directory"] != os.path.normpath(directory) or action["arguments"] != argv
            or not isinstance(action["compiler"], str) or not action["compiler"].strip()
            or not re.fullmatch("[0-9a-f]{64}", hashes[action["source"]])
            or not re.fullmatch("[0-9a-f]{64}", action["original_sha256"])
            or action["original_sha256"] != action["probe_sha256"]):
        raise ValueError("Invalid call context compiler evidence")


def native_definitions(folder, root, row, scope, findings):
    xml = payload(folder / "analysis.xml", row["call_context"]["xml_sha256"])
    native = read_xml(xml)
    action = dict(profile=row["profile"], target=row["target"], batch=1)
    if sum(f["action"] == action for f in findings) != sum(r["id"] != "checkersReport" for r in native):
        raise ValueError("Call context batch and native XML disagree")
    return definitions(native, root, scope)


def replay(directory, row, entries, hashes, scope, findings):
    context = row["call_context"]
    root = PurePosixPath(context["root"])
    batch = context["directory"]
    if (not root.is_absolute() or not re.fullmatch(r"cppcheck-[a-z0-9_-]+", batch)
            or not batch.startswith(f"cppcheck-{row['profile']}-")):
        raise ValueError("Invalid call context directory")
    folder = directory / "artifacts" / batch
    regular(folder, folder=True)
    symbols = native_definitions(folder, root, row, scope, findings)
    if any(not re.fullmatch("[0-9a-f]{64}", hashes[header]) for header, *_ in symbols):
        raise ValueError("Missing header fingerprint")
    calls = defaultdict(list)
    headers = set()
    for action in context["actions"]:
        check_action(action, entries, hashes)
        data = payload(folder / f"context-{action['index']}.ci", action["graph_sha256"])
        for (header, line, col, symbol), edge in gcc_graph.edges(data, root, action):
            headers.add(header)
            name = context["aliases"].get(header, header)
            calls[name, line, col, symbol].append(edge)
    for header, name in context["aliases"].items():
        if header not in headers or header == name or hashes[header] != hashes[name]:
            raise ValueError("Inconsistent call context header alias")
    return symbols, calls


def verify_context(directory, run, sources, findings, policy):
    rules = policy["configured_policy"]
    profiles = {p["name"]: p["call_context"] for p in rules["profiles"]}
    files = run["selection"].get("resolved_files", [])
    whole = checks_unused(rules, PurePosixPath(files[0]) if files else None)
    scope = Scope(PurePosixPath("/"), rules, effective=policy["effective_excluded_directories"])
    expected = {}
    for row in sources.get("compilation", {}).get("inputs", []):
        names = profiles[row["profile"]]
        if bool(names and whole and row["selected"]) != ("call_context" in row):
            raise ValueError("Call context selection and policy disagree")
        if "call_context" not in row:
            continue
        validate_context("call_context", rules, names)
        check_inventory(row, names, scope)
        regular(directory / "artifacts", folder=True)
        entries = database(directory, run, sources, row["database"])
        symbols, calls = replay(directory, row, entries, sources["input_sha256"], scope, findings["findings"])
        for i, decision in declarations(row, findings["findings"], symbols, calls):
            expected[f"call_context/{i}"] = decision
    check_decisions(findings, expected)


def check_decisions(findings, expected):
    recorded = {key: value for key, value in findings["declarations"].items()
                if key.startswith("call_context/") or value["scope"] == "call_context"}
    used = set()
    for i, finding in enumerate(findings["findings"]):
        keys = finding["matches"]
        if recorded.keys() & set(keys):
            if keys != [f"call_context/{i}"] or recorded[keys[0]] != expected.get(keys[0]):
                raise ValueError("Unsupported call context decision")
            used.update(keys)
    if used != recorded.keys():
        raise ValueError("Unmatched call context declaration")
