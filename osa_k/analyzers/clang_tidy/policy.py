"""Validate clang-tidy policy fields."""

import re
from typing import NotRequired

from osa_k.analyzers.clang_common.policy import ANCHORS, validate_origins
from osa_k.policy.schema import validate_paths, validate_project_file

from .settings import API_OPTIONS

STANDARD_CHECKS = (
    "bugprone-branch-clone",
    "bugprone-chained-comparison",
    "bugprone-implicit-widening-of-multiplication-result",
    "bugprone-infinite-loop",
    "bugprone-integer-division",
    "bugprone-macro-repeated-side-effects",
    "bugprone-misplaced-operator-in-strlen-in-alloc",
    "bugprone-misplaced-pointer-arithmetic-in-alloc",
    "bugprone-misplaced-widening-cast",
    "bugprone-multiple-statement-macro",
    "bugprone-not-null-terminated-result",
    "bugprone-redundant-branch-condition",
    "bugprone-sizeof-expression",
    "bugprone-string-literal-with-embedded-nul",
    "bugprone-suspicious-enum-usage",
    "bugprone-suspicious-include",
    "bugprone-suspicious-memory-comparison",
    "bugprone-suspicious-memset-usage",
    "bugprone-suspicious-missing-comma",
    "bugprone-suspicious-realloc-usage",
    "bugprone-suspicious-semicolon",
    "bugprone-suspicious-string-compare",
    "bugprone-swapped-arguments",
    "bugprone-terminating-continue",
    "bugprone-too-small-loop-variable",
    "bugprone-unchecked-string-to-number-conversion",
    "bugprone-unused-return-value",
    "linuxkernel-must-check-errs",
)

SCHEMA = {
    "string_compare_functions": [str],
    "checked_functions": [str],
    "anchors": ANCHORS,
    "extra_checks": [str],
    "disabled_checks": [{"id": str, "reason": str}],
    "check_options": [{"name": str, "value": str, "reason": str}],
    "compiler_warnings": [{"id": str, "requires_flag": str, "file": NotRequired[str], "reason": str}],
    "macro_exceptions": [{"id": str, "message": str, "macro": str,
                          "source_pattern": str,
                          "file": str, "reason": str}],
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


def enabled_checks(path, policy):
    disabled = [row["id"] for row in policy["disabled_checks"]]
    if len(set(disabled)) != len(disabled) or set(disabled).difference(STANDARD_CHECKS):
        raise ValueError(f"{path}: disable only distinct standard checks")
    extra = policy.pop("extra_checks")
    if (len(set(extra)) != len(extra) or set(extra).intersection(STANDARD_CHECKS)
            or any(not re.fullmatch(r"(?:bugprone|linuxkernel)-[a-z0-9-]+", name) for name in extra)):
        raise ValueError(f"{path}: expected unique additional C clang-tidy checks")
    checks = [name for name in STANDARD_CHECKS if name not in disabled] + extra
    if not checks:
        raise ValueError(f"{path}: need at least one enabled clang-tidy check")
    return checks


def validate(path, policy, settings, _project):
    validate_origins(path, policy)
    policy["checks"] = enabled_checks(path, policy)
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
    for rule in policy["macro_exceptions"]:
        if (rule["id"] not in policy["checks"] or
                not re.fullmatch(r"[A-Za-z_]\w*", rule["macro"])):
            raise ValueError(f"{path}: macro exception requires an enabled check "
                             "and macro name")
        validate_paths(path, [rule["file"]])
        try:
            re.compile(rule["source_pattern"])
        except re.error as error:
            raise ValueError(f"{path}: invalid macro source pattern: {error}") from error
