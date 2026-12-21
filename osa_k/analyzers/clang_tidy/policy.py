"""Validate clang-tidy policy fields."""

import re
from typing import NotRequired

from osa_k.analyzers.clang_common.policy import ANCHORS, validate_origins
from osa_k.policy.schema import validate_project_file

from .settings import API_OPTIONS

ASSIGNMENT = "bugprone-assignment-in-if-condition"

SCHEMA = {
    "string_compare_functions": [str],
    "checked_functions": [str],
    "anchors": ANCHORS,
    "checks": [str],
    "check_options": [{"name": str, "value": str, "reason": str}],
    "compiler_warnings": [{"id": str, "requires_flag": str, "file": NotRequired[str], "reason": str}],
    "macro_exceptions": [{"id": str, "message": str, "origin": str, "macro": str,
                          "file": str, "source_pattern": NotRequired[str], "reason": str}],
    "external_diagnostics": [{"origin": str, "reason": str}],
}


def extensions(path, policy):
    options = {}
    for key, name in API_OPTIONS.items():
        entries = policy[key]
        if not entries:
            continue
        if name.split(".")[0] not in policy["checks"]:
            raise ValueError(f"{path}: {key} requires an enabled check")
        if len(set(entries)) != len(entries) or any(";" in entry for entry in entries):
            raise ValueError(f"{path}: expected distinct {key} entries without separators")
        if key == "string_compare_functions" and any(
                not entry.isascii() or not entry.isidentifier() for entry in entries):
            raise ValueError(f"{path}: expected individual C function names in {key}")
        options[name] = entries
    return options


def validate_options(path, policy):
    names = [row["name"] for row in policy["check_options"]]
    if set(names).intersection(API_OPTIONS.values()):
        raise ValueError(f"{path}: use typed API lists instead of check_options")
    if len(names) != len(set(names)) or any(name.split(".")[0] not in policy["checks"]
                                            for name in names):
        raise ValueError(f"{path}: options must be unique and belong to an enabled check")


def validate(path, policy, settings, _project):
    validate_origins(path, policy)
    if (not policy["checks"] or len(set(policy["checks"])) != len(policy["checks"]) or
            any(not re.fullmatch(r"(?:bugprone|linuxkernel)-[a-z0-9-]+", check)
                for check in policy["checks"])):
        raise ValueError(f"{path}: checks must be unique, explicit C clang-tidy names")
    settings["extensions"] = extensions(path, policy)
    validate_options(path, policy)
    for index, rule in enumerate(policy["compiler_warnings"]):
        location = f"{path}.compiler_warnings[{index}]"
        if "file" in rule:
            validate_project_file(location, rule["file"])
        if (not re.fullmatch(r"clang-diagnostic-[a-z0-9-]+", rule["id"]) or
                rule["id"] == "clang-diagnostic-error"):
            raise ValueError(f"{path}: unsupported compiler compatibility warning")
        if not rule["requires_flag"].startswith("-W"):
            raise ValueError(f"{path}: compiler warning requires an original warning flag")
    for index, rule in enumerate(policy["macro_exceptions"]):
        validate_macro(f"{path}.macro_exceptions[{index}]", rule, policy["checks"])


def validate_macro(path, rule, checks):
    validate_project_file(path, rule["file"])
    if rule["origin"] not in {"project", "kernel"}:
        raise ValueError(f"{path}: expected project or kernel macro origin")
    if rule["id"] not in checks or not re.fullmatch(r"[A-Za-z_]\w*", rule["macro"], re.ASCII):
        raise ValueError(f"{path}: macro exception requires an enabled check and macro name")
    if "source_pattern" not in rule:
        if rule["id"] != ASSIGNMENT:
            raise ValueError(f"{path}: missing source_pattern")
        return
    try:
        re.compile(rule["source_pattern"])
    except re.error as error:
        raise ValueError(f"{path}: invalid macro source pattern: {error}") from error
