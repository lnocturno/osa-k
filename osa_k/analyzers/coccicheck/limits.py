"""Audit parser limitations separately from findings and inline exceptions."""

from collections import defaultdict
from itertools import zip_longest
from pathlib import PurePosixPath
import re

from osa_k.integration.scope import Scope
from osa_k.policy.schema import validate, validate_paths
from .compat import tool_warning


def validate_skipped(rows, ruleset, digests, excluded):
    names = [row["rule"] for row in rows]
    validate_paths("skipped_rules", names)
    recorded = {key.removeprefix("skipped_rule/") for key in digests if key.startswith("skipped_rule/")}
    if (len(names) != excluded or len(recorded) != excluded or set(names) != recorded
            or names and not ruleset["skip_non_report_rules"]
            or any(row["reason"] != "no_report_mode" or not row["rule"].endswith(".cocci") for row in rows)
            or any(not re.fullmatch("[0-9a-f]{64}", digests[f"skipped_rule/{name}"]) for name in names)):
        raise ValueError("Invalid skipped Coccinelle rules")


def validate_limits(sources, coverage, policy):
    ruleset = policy["configured_policy"]
    scope = Scope(PurePosixPath("/"), ruleset, effective=policy["effective_excluded_directories"])
    allowance = ruleset["macro_definition_errors"]
    selected = set(sources["selected"])

    def eligible(name):
        # --include-headers may expose definitions outside the primary input list.
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or path.as_posix() != name:
            return False
        if name not in selected and path.suffix != ".h":
            return False
        path = scope.root / path
        return scope.contains(path) and scope.exclusion(path) is None

    data = sources["coccinelle"]
    validate(data, {
        "skipped_rules": [dict(rule=str, reason=str)],
        "coverage_limits": [dict(file=str, line=int, name=str, message=str, reason=str,
                                 definition_sha256=str, occurrences=int, rules=dict)],
        "tool_warnings": [dict(rule=str, message=str, reason=str, occurrences=int)],
    }, "coccinelle")
    digests = sources["input_sha256"]
    validate_skipped(data["skipped_rules"], ruleset, digests, coverage["excluded"])
    rules = {name[5:] for name in digests if name.startswith("rule/")}
    if len(rules) != coverage["completed"] or sources["completed"] != sources["selected"]:
        raise ValueError("Incomplete Coccinelle rule or source inventory")
    for row in data["tool_warnings"]:
        reason = tool_warning(row["rule"], row["message"], digests.get("rule/" + row["rule"]))
        if reason != row["reason"] or row["occurrences"] < 1:
            raise ValueError("Unknown Coccinelle compatibility notice")
    seen = set()
    for row in data["coverage_limits"]:
        key = row["file"], row["line"], row["message"]
        counts = row["rules"]
        if (key in seen or not allowance["enabled"] or row["reason"] != allowance["reason"]
                or row["line"] < 1 or not eligible(row["file"])
                or not re.fullmatch("[0-9a-f]{64}", row["definition_sha256"])
                or not counts or counts.keys() - rules
                or any(type(n) is not int or n < 1 for n in counts.values())
                or sum(counts.values()) != row["occurrences"]):
            raise ValueError("Invalid Coccinelle coverage limitation")
        seen.add(key)


def compare_limits(previous, current):
    """Match repeated definitions by source order, independent of line movement."""
    def grouped(rows):
        groups = defaultdict(list)
        for row in sorted(rows, key=lambda row: row["line"]):
            groups[row["file"], row["name"], row["definition_sha256"], row["message"]].append(row)
        return groups

    old, new = grouped(previous), grouped(current)
    result = dict(added=[], removed=[], changed=[])
    for key in sorted(old.keys() | new.keys()):
        for before, after in zip_longest(old[key], new[key]):
            if before is None:
                result["added"].append(after)
            elif after is None:
                result["removed"].append(before)
            elif before["rules"] != after["rules"]:
                result["changed"].append(dict(before=before, after=after))
    return result
