"""cppcheck settings and coverage limits."""

import re

from osa_k.policy.models import named_models
from osa_k.policy.schema import fill_defaults, validate, validate_project_file

from .policy import CATEGORIES

OPTIONS = ("--inline-suppr",)
POLICY_DEFAULTS = {
    "enabled": list(CATEGORIES), "inconclusive": True, "check_level": "exhaustive",
    "advisories": [], "callback_patterns": [], "omitted_system_headers": [],
    "unmatched_inline_advice": {"enabled": False, "reason": "Unmatched suppressions remain blocking."},
}
PROFILE_DEFAULTS = {"shared_headers": []}
BUILD_DEFAULTS = {"source_macros": [], "include_dirs": [], "undefines": []}
FORCED_INCLUDE = {"model": str, "when_exists": str}


def resolve_profiles(profiles, models):
    used = set()

    def resolve(name):
        if not isinstance(name, str) or name not in models:
            raise ValueError(f"Unknown Cppcheck model: {name}")
        used.add(name)
        return models[name]

    for name, profile in profiles.items():
        libraries = profile["libraries"]
        if not libraries:
            raise ValueError(f"{name}: expected at least one Cppcheck library")
        for index, lib in enumerate(libraries):
            if isinstance(lib, dict) and set(lib) == {"model"}:
                libraries[index] = resolve(lib["model"])
            elif not isinstance(lib, str) or not lib.strip() or "/" in lib:
                raise ValueError(f"{name}: invalid Cppcheck library: {lib}")
        if "forced_include" not in profile:
            continue
        include = profile["forced_include"]
        validate(include, FORCED_INCLUDE, f"{name}.forced_include")
        condition = include["when_exists"]
        validate_project_file(f"{name}.forced_include.when_exists", condition)
        profile["forced_include"] = dict(path=resolve(include["model"]), when_exists=condition)
    if unused := models.keys() - used:
        raise ValueError(f"Unused Cppcheck models: {sorted(unused)}")


def profile_build(path, row):
    build = row.pop("build")
    fill_defaults(build, BUILD_DEFAULTS)
    if not isinstance(build.get("target"), str) or not build["target"].strip():
        raise ValueError(f"{path}: missing build.target for Cppcheck profile {row['name']}")
    if build.get("source_inventory", "tracked") not in ("tracked", "target"):
        raise ValueError(f"{path}: invalid build.source_inventory for {row['name']}")
    if set(build) - {"source_inventory", "forced_include"} != {"target", "libraries", *BUILD_DEFAULTS}:
        raise ValueError(f"{path}: invalid build fields for {row['name']}")
    for key in ("include_dirs", "undefines", "source_macros"):
        validate(build[key], [str], f"{path}.{key}")
    names = build["source_macros"]
    if len(set(names)) != len(names) or any(not re.fullmatch(r"[a-zA-Z_]\w*", key) for key in names):
        raise ValueError(f"{path}: expected distinct macro names")
    if not isinstance(build["libraries"], list):
        raise ValueError(f"{path}: invalid libraries for {row['name']}")
    return build


def configure(path, data, models):
    profiles = {}
    rows = data.get("profiles")
    if not isinstance(rows, list):
        raise ValueError(f"{path}: expected a list of profiles")
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                or not isinstance(row.get("build"), dict) or row["name"] in profiles):
            raise ValueError(f"{path}: expected unique profiles with build settings")
        fill_defaults(row, PROFILE_DEFAULTS)
        profiles[row["name"]] = profile_build(path, row)
    try:
        resolve_profiles(profiles, named_models(models))
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"{path}: invalid Cppcheck build settings: {error}") from error
    return {"profiles": profiles}


def describe(data):
    result = {"models": data["models"]}
    result.update(
        options=OPTIONS, profiles=data["profiles"],
        coverage_limitations={
            "kernel_headers": "Each kernel profile omits detected kernel header bodies. "
                              "Generated macros and models provide partial API coverage.",
            "userspace_headers": "Library models provide partial contracts. Check the "
                                 "policy for omitted headers and known dependencies.",
            "compiler_semantics": "Compiler probes supply widths and feature queries. "
                                  "Attributes and layout require real builds. Cppcheck "
                                  "does not fully model __int128, assembly or kernel concurrency.",
        },
        native_libraries={name: [library for library in profile["libraries"]
                                if "/" not in library]
                          for name, profile in data["profiles"].items()},
        limitations=["Native inline suppressions omit diagnostics before output; "
                     "inventory is not hit counts."],
    )
    return result
