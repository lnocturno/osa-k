"""Shared JSON structure and source selection invariants for every driver."""

from pathlib import Path
from typing import NotRequired, get_args, get_origin
import re

IDENTIFIER = r"[a-z][a-z0-9_-]*"

SHARED = {
    "version": int,
    "source_suffixes": [str],
    "diagnostic_dependencies": [{"directory": str, "reason": str}],
    "exclude_files": [{"glob": str, "reason": str}],
    "exclude_directories": [{"path": NotRequired[str], "glob": NotRequired[str],
                             "unless_env": NotRequired[str], "submodule": NotRequired[bool], "reason": str}],
    "extra_exclusions_env": str,
}
COMMON = {*SHARED, "source_roots", "coverage", "required_coverage"}


def validate_groups(groups):
    if not isinstance(groups, dict):
        raise ValueError("Expected a mapping of coverage groups")
    for name, paths in groups.items():
        validate(paths, [str], f"source_groups.{name}")
        if not re.fullmatch(IDENTIFIER, name) or not paths or len(paths) != len(set(paths)):
            raise ValueError(f"Expected a named coverage group with nonempty, unique paths: {name!r}")
        validate_paths("source_groups", paths)
        if "." in paths:
            raise ValueError(f"Expected a file pattern in coverage group {name!r}")


def validate_coverage_sets(groups, sets):
    if not isinstance(sets, dict) or bool(groups) != bool(sets):
        raise ValueError("Declare source_groups and coverage_sets together")
    for name, members in sets.items():
        validate(members, [str], f"coverage_sets.{name}")
        if not re.fullmatch(IDENTIFIER, name) or not members or len(members) != len(set(members)):
            raise ValueError(f"Expected a named coverage set with nonempty, distinct groups: {name!r}")
        if unknown := set(members) - groups.keys():
            raise ValueError(f"Unknown coverage groups in {name}: {sorted(unknown)}")


def fill_defaults(data, defaults):
    """Expand absent fields only. An explicit null still fails validation."""
    for key, value in defaults.items():
        if key not in data:
            data[key] = value.copy() if isinstance(value, (list, dict)) else value


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate policy key: {key}")
        result[key] = value
    return result


def validate_object(value, schema, location):
    if not isinstance(value, dict):
        raise ValueError(f"{location}: expected an object")
    missing = [key for key, child in schema.items()
               if key not in value and get_origin(child) is not NotRequired]
    extra = value.keys() - schema.keys()
    if missing or extra:
        issues = []
        if extra:
            issues.append("unknown fields " + ", ".join(sorted(extra)))
        if missing:
            issues.append("missing fields " + ", ".join(sorted(missing)))
        raise ValueError(f"{location}: " + ". ".join(issues))
    for key in value:
        child = schema[key]
        if get_origin(child) is NotRequired:
            child, = get_args(child)
        validate(value[key], child, f"{location}.{key}")


def validate(value, schema, location):
    """Reject misspelled, missing and mistyped policy fields before using them."""
    if isinstance(schema, dict):
        validate_object(value, schema, location)
    elif isinstance(schema, list):
        if not isinstance(value, list):
            raise ValueError(f"{location}: expected a list")
        for index, item in enumerate(value):
            validate(item, schema[0], f"{location}[{index}]")
    elif type(value) is not schema:
        raise ValueError(f"{location}: expected {schema.__name__}")
    elif schema is str and not value.strip() and not location.endswith(
            (".unless_env", ".extra_exclusions_env")):
        raise ValueError(f"{location}: empty value")


def validate_paths(path, paths):
    for item in paths:
        if "\0" in item or Path(item).is_absolute() or ".." in Path(item).parts or item != Path(item).as_posix():
            raise ValueError(f"{path}: expected a normalized repository-relative path: {item}")


def validate_project_file(location, name):
    validate_paths(location, [name])
    if name == ".":
        raise ValueError(f"{location}: expected a project file")


def validate_literal_directory(path, directory):
    if directory == "." or "*" in directory or "?" in directory:
        raise ValueError(f"{path}: expected a literal directory name: {directory}")


def validate_scope_variable(path, name):
    if not (name.isascii() and name.isidentifier()):
        raise ValueError(f"{path}: invalid scope variable: {name}")
    if name in {"BUILD_JOBS", "OSA_K_DIR", "PYTHONDONTWRITEBYTECODE", "V"}:
        raise ValueError(f"{path}: OSA-K controls {name}, use a project variable for source selection")


def validate_exclusions(path, policy):
    if variable := policy["extra_exclusions_env"]:
        validate_scope_variable(path, variable)
    for rule in policy["exclude_directories"]:
        fill_defaults(rule, {"submodule": False, "unless_env": ""})
        if ("path" in rule) == ("glob" in rule):
            raise ValueError(f"{path}: specify exactly one directory path or glob")
        if "glob" in rule and (not rule["glob"].startswith("**/") or rule["submodule"]):
            raise ValueError(f"{path}: expected **/directory for a non-submodule glob")
        directory = rule["path"] if "path" in rule else rule["glob"][3:]
        validate_paths(path, [directory])
        validate_literal_directory(path, directory)
        if condition := rule["unless_env"]:
            key, _, value = condition.partition("=")
            validate_scope_variable(path, key)
            if not value or "\0" in value:
                raise ValueError(f"{path}: expected VARIABLE=value: {condition}")


def validate_selection(path, policy):
    """Check the manifest once, before selecting any analyzer."""
    if ("source_groups" in policy) != ("coverage_sets" in policy):
        raise ValueError("Declare source_groups and coverage_sets together")
    fill_defaults(policy, {"source_suffixes": [".c", ".h"], "exclude_files": [],
                           "exclude_directories": [], "extra_exclusions_env": "", "diagnostic_dependencies": []})
    groups = policy.setdefault("source_groups", {})
    validate_groups(groups)
    validate_coverage_sets(groups, policy.setdefault("coverage_sets", {}))
    scopes = policy.get("scopes")
    if not isinstance(scopes, dict) or not scopes:
        raise ValueError("Expected project scopes")
    validate(policy, {**SHARED, "source_groups": dict, "coverage_sets": dict,
                      "scopes": {key: [str] for key in scopes}}, str(path))
    if policy["version"] != 1:
        raise ValueError(f"{path}: unsupported project version")
    for key, roots in scopes.items():
        if not key.strip() or not roots or len(roots) != len(set(roots)):
            raise ValueError(f"Invalid project scope: {key!r}")
        validate_paths(path, roots)
    directories = [row["directory"] for row in policy["diagnostic_dependencies"]]
    validate_paths(path, directories)
    for directory in directories:
        validate_literal_directory(path, directory)
    if len(set(directories)) != len(directories):
        raise ValueError(f"{path}: expected distinct dependency subdirectories")
    suffixes = policy["source_suffixes"]
    if not suffixes or len(suffixes) != len(set(suffixes)) or set(suffixes) - {".c", ".h"}:
        raise ValueError(f"{path}: expected a nonempty, unique subset of .c and .h")
    validate_exclusions(path, policy)
