"""Validate cppcheck policy fields."""

import re
from pathlib import Path
from typing import NotRequired

from osa_k.integration.scope import git_names
from osa_k.policy.schema import IDENTIFIER, validate_paths
from .exceptions import PROTECTED_IDS

CATEGORIES = ("warning", "performance", "portability", "style", "information", "missingInclude")

SCHEMA = {
    "enabled": [str], "inconclusive": bool, "check_level": str,
    "enable_unused_functions_in_full_project": bool,
    "advisories": [{"id": str, "file": NotRequired[str], "dependency_header": NotRequired[str],
                    "profiles": [str], "reason": str}],
    "callback_patterns": [{"name": str, "id": str, "file": str, "profiles": [str],
                           "return_type": str, "parameter_type": str,
                           "registration_containers": [str],
                           "registrations": [{"macro": str, "arity": int,
                                              "callback_arguments": [int]}], "reason": str}],
    "omitted_system_headers": [{"profiles": [str], "source_roots": [str], "dependency_headers": [str],
                                "headers": [str], "reason": str}],
    "unmatched_inline_advice": {"enabled": bool, "reason": str},
    "profiles": [{
        "name": str, "roots": [str], "shared_headers": [str], "call_context": [str],
    }],
}


def validate_roots(path, row, scope, target, roots):
    if not row["roots"]:
        raise ValueError(f"{path}: profile {row['name']} has no roots")
    paths = [*row["roots"], *row["shared_headers"]]
    validate_paths(path, paths)
    for directory in paths:
        if not any(Path(directory).is_relative_to(root) for root in scope):
            raise ValueError(f"{path}: profile {row['name']} outside source scope: {directory}")
    for root in map(Path, row["roots"]):
        for previous in roots.setdefault(target, []):
            if previous.is_relative_to(root) or root.is_relative_to(previous):
                raise ValueError(f"{path}: overlapping profiles for {target}: {previous}, {root}")
        roots[target].append(root)


def validate_context(path, policy, names):
    if names and not policy["enable_unused_functions_in_full_project"]:
        raise ValueError(f"{path}: call_context requires unusedFunction")
    validate_paths(path, names)
    if len(set(names)) != len(names):
        raise ValueError(f"{path}: duplicate call_context source")
    for name in names:
        if (Path(name).suffix != ".c" or any(c in name for c in "*?[]")
                or any(Path(name).is_relative_to(root) for root in policy["source_roots"])):
            raise ValueError(f"{path}: expected an exact call_context C file outside source roots: {name}")


def validate_profiles(path, policy, profiles, targets):
    if not profiles:
        raise ValueError(f"{path}: expected at least one profile")
    if not targets:
        raise ValueError(f"{path}: Cppcheck requires targets in project.json")
    roots = {}
    for row in policy["profiles"]:
        name = row["name"]
        if not re.fullmatch(IDENTIFIER, name):
            raise ValueError(f"{path}: invalid Cppcheck profile name: {name!r}")
        build = profiles[name]
        target = build["target"]
        if target not in targets:
            raise ValueError(f"{path}: unknown compilation target for {name}: {target!r}")
        build["kind"] = targets[target]
        build.setdefault("source_inventory", "tracked" if build["kind"] == "userspace" else "target")
        validate_roots(path, row, policy["source_roots"], target, roots)
        validate_context(path, policy, row["call_context"])


def validate_header(path, header):
    if (not re.fullmatch(r"[A-Za-z0-9_./-]+\.h", header) or Path(header).is_absolute()
            or ".." in Path(header).parts or header != Path(header).as_posix()):
        raise ValueError(f"{path}: expected an exact relative header name: {header}")


def validate_advisories(path, policy, profiles):
    seen = set()
    for rule in policy["advisories"]:
        if ("file" in rule) == ("dependency_header" in rule):
            raise ValueError(f"{path}: advisory requires exactly one file or dependency_header")
        names = rule["profiles"]
        key = rule["id"], rule.get("file"), rule.get("dependency_header"), frozenset(names)
        if (not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", rule["id"])
                or rule["id"] in PROTECTED_IDS or key in seen):
            raise ValueError(f"{path}: advisory IDs must be exact, unprotected and unique")
        if not names or len(names) != len(set(names)) or set(names) - profiles.keys():
            raise ValueError(f"{path}: advisory profiles must be distinct, supported and nonempty")
        if "file" in rule:
            validate_paths(path, [rule["file"]])
        else:
            validate_header(path, rule["dependency_header"])
            if any(profiles[name]["kind"] != "userspace" for name in names):
                raise ValueError(f"{path}: dependency_header requires userspace profiles")
        seen.add(key)


def validate_callbacks(path, policy, profiles):
    seen = set()
    for rule in policy["callback_patterns"]:
        if (not re.fullmatch(r"[A-Za-z_]\w*", rule["name"]) or rule["name"] in seen
                or rule["id"] != "constParameterCallback"):
            raise ValueError(f"{path}: callback patterns require unique names "
                             "and constParameterCallback")
        seen.add(rule["name"])
        if (Path(rule["file"]).is_absolute() or ".." in Path(rule["file"]).parts
                or not rule["profiles"] or len(rule["profiles"]) != len(set(rule["profiles"]))
                or set(rule["profiles"]) - profiles.keys()):
            raise ValueError(f"{path}: callback patterns require relative files "
                             "and supported profiles")
        if (not re.fullmatch(r"[A-Za-z_]\w*", rule["return_type"])
                or not re.fullmatch(r"struct [A-Za-z_]\w* \*", rule["parameter_type"])):
            raise ValueError(f"{path}: callback signature requires an exact return type "
                             "and struct pointer")
        macros = [entry["macro"] for entry in rule["registrations"]]
        containers = rule["registration_containers"]
        if (not macros or len(macros) != len(set(macros))
                or len(containers) != len(set(containers))
                or any(not re.fullmatch(r"[A-Za-z_]\w*", macro)
                       for macro in macros + containers)):
            raise ValueError(f"{path}: callback registration macros must be exact and unique")
        for registration in rule["registrations"]:
            slots = registration["callback_arguments"]
            if (not slots or len(slots) != len(set(slots))
                    or any(slot < 1 or slot > registration["arity"] for slot in slots)):
                raise ValueError(f"{path}: callback arguments must be unique one-based "
                                 "positions within arity")


def validate_omissions(path, policy, profiles):
    owned = set(policy["source_roots"])
    imported = {row["directory"] for row in policy["diagnostic_dependencies"]} - owned
    requested = set()
    for group in policy["omitted_system_headers"]:
        names = group["profiles"]
        if not names or len(set(names)) != len(names) or set(names) - profiles.keys():
            raise ValueError(f"{path}: omitted header profiles must be distinct and known")
        if (not group["source_roots"] or
                len(set(group["source_roots"])) != len(group["source_roots"]) or
                set(group["source_roots"]) - owned - imported):
            raise ValueError(f"{path}: omitted header roots must be selected source roots or dependencies")
        requested.update(imported.intersection(group["source_roots"]))
        if not group["headers"] or len(group["headers"]) != len(set(group["headers"])):
            raise ValueError(f"{path}: omitted header names must be nonempty and unique")
        dependencies = group["dependency_headers"]
        if dependencies and (len(dependencies) != len(set(dependencies)) or
                any(profiles[name]["kind"] != "userspace" for name in names) or
                set(group["source_roots"]) - {root for item in policy["profiles"]
                                              if item["name"] in names
                                              for root in item["roots"]}):
            raise ValueError(f"{path}: dependency headers require unique names and userspace roots")
        for header in [*group["headers"], *dependencies]:
            validate_header(path, header)
    return requested


def bind_headers(root, settings, owned, requested):
    # Bind only tracked dependency headers. The project still owns any
    # nested source root, even if a parent is an imported driver tree.
    specs = [":(top,literal)" + name for name in sorted(requested)]
    files = git_names(root, "ls-files", "-z", "--", *specs)
    headers, aliases = [], {}
    for name in sorted(files):
        source = root / name
        if (source.suffix != ".h" or not source.is_file()
                or any(Path(name).is_relative_to(directory) for directory in owned)):
            continue
        if source.resolve() == source:
            headers.append(name)
        elif source.is_symlink() and source.resolve().is_relative_to(root):
            aliases[name] = source.resolve().relative_to(root).as_posix()
    settings["model_sources"] = headers
    settings["header_aliases"] = aliases


def validate(path, policy, settings, project):
    # The absolute checkout path is a literal prefix in native suppressions.
    if any(char in str(project.paths.root) for char in "*?"):
        raise ValueError(f"Cppcheck cannot use '*' or '?' in the project root: {project.paths.root}")
    enabled = policy["enabled"]
    if not enabled or len(enabled) != len(set(enabled)) or set(enabled).difference(CATEGORIES):
        raise ValueError(f"{path}: enabled requires distinct categories from {', '.join(CATEGORIES)}. "
                         "Use enable_unused_functions_in_full_project for unusedFunction.")
    profiles = settings["profiles"]
    validate_profiles(path, policy, profiles, project.ops.targets)
    validate_advisories(path, policy, profiles)
    validate_callbacks(path, policy, profiles)
    requested = validate_omissions(path, policy, profiles)
    if requested:
        bind_headers(project.paths.root, settings, policy["source_roots"], requested)
    if policy["check_level"] not in {"reduced", "normal", "exhaustive"}:
        raise ValueError(f"{path}: unsupported check_level")
