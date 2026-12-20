"""Read the project policy and render Linux Checkpatch options."""

import re
from pathlib import Path

SCHEMA = {
    "version_comparisons": [{
        "codes": [{"name": str, "constructor": str, "arity": int}],
        "integers": [str], "reason": str,
    }],
    "logging_calls": [{"file_glob": str, "names": [str], "reason": str}],
    "strict": bool,
    "max_line_length": int,
    "disabled_checks": [{"id": str, "reason": str}],
    "macro_body_layouts": [
        {"file_glob": str, "macro": str, "first_entry_pattern": str, "reason": str}
    ],
    "line_layouts": [{"rule": str, "file_glob": str, "source_pattern": str, "reason": str}],
}


def identifiers(names):
    return names and len(names) == len(set(names)) and all(
        re.fullmatch(r"[a-zA-Z_]\w*", name, re.ASCII) for name in names)


def validate_layouts(path, policy):
    for rule in policy["macro_body_layouts"] + policy["line_layouts"] + policy["logging_calls"]:
        if Path(rule["file_glob"]).is_absolute() or ".." in Path(rule["file_glob"]).parts:
            raise ValueError(f"{path}: layout globs must be repository-relative")
        if "names" in rule:
            if not identifiers(rule["names"]):
                raise ValueError(f"{path}: invalid logging function names")
            continue
        try:
            re.compile(rule.get("source_pattern", rule.get("first_entry_pattern")))
        except re.error as exc:
            raise ValueError(f"{path}: invalid layout pattern: {exc}") from exc
    for rule in policy["macro_body_layouts"]:
        if not re.fullmatch(r"[A-Za-z_]\w*", rule["macro"]):
            raise ValueError(f"{path}: invalid layout macro")
    for rule in policy["line_layouts"]:
        if rule["rule"] not in {
            "LONG_LINE",
            "LONG_LINE_COMMENT",
            "AVOID_EXTERNS",
            "FUNCTION_ARGUMENTS",
        }:
            raise ValueError(f"{path}: unsupported line layout rule")


def validate(path, policy, _settings, _project):
    ids = [rule["id"] for rule in policy["disabled_checks"]]
    if len(ids) != len(set(ids)) or any(not re.fullmatch(r"[A-Z][A-Z0-9_]*", id_) for id_ in ids):
        raise ValueError(f"{path}: disabled checks must have unique diagnostic IDs")
    for rule in policy["version_comparisons"]:
        names = [item["name"] for item in rule["codes"]] + rule["integers"]
        if not identifiers(names) or any(
                not identifiers([item["constructor"]]) or item["arity"] < 1 for item in rule["codes"]):
            raise ValueError(f"{path}: invalid version comparison identifiers or arity")
    validate_layouts(path, policy)
    if policy["max_line_length"] <= 0:
        raise ValueError(f"{path}: max_line_length must be positive")


def checkpatch_config(policy):
    """Render the only native configuration from reviewed policy and fixed flags."""
    options = ["--no-tree", "--show-types"]
    if policy["strict"]:
        options.append("--strict")
    options.append(f"--max-line-length={policy['max_line_length']}")
    if policy["disabled_checks"]:
        options.append("--ignore " + ",".join(rule["id"] for rule in policy["disabled_checks"]))
    return "\n".join(options) + "\n"
