"""Generate the editor schemas for project-owned analyzer configs."""

import json
from pathlib import Path
from typing import NotRequired, get_args, get_origin

from osa_k.registry import ANALYZERS
from osa_k.policy.schema import IDENTIFIER
from osa_k.analyzers.cppcheck.policy import CATEGORIES
from osa_k.analyzers.clang_common.policy import ORIGINS
from osa_k.analyzers.clang_tidy.policy import ASSIGNMENT
from osa_k.analyzers.cppcheck.settings import BUILD_DEFAULTS, FORCED_INCLUDE, PROFILE_DEFAULTS

HERE = Path(__file__).parent
TEXT = {"type": "string", "pattern": r"\S"}
PROJECT_FILE = {"type": "string", "pattern": r"^(?=.*\S)(?!(?:.*/)?[.]{1,2}(?:/|$))[^/\x00]+(?:/[^/\x00]+)*$"}


def structure(fields, *, optional=()):
    return {"type": "object", "additionalProperties": False,
            "required": [key for key in fields if key not in optional], "properties": fields}


def describe(value):
    if isinstance(value, dict):
        optional = {key for key, child in value.items() if get_origin(child) is NotRequired}
        return structure({key: describe(child) for key, child in value.items()}, optional=optional)
    if get_origin(value) is NotRequired:
        return describe(get_args(value)[0])
    if isinstance(value, list):
        return {"type": "array", "items": describe(value[0])}
    return {str: TEXT, bool: {"type": "boolean"}, int: {"type": "integer"}}[value]


def with_defaults(schema, defaults):
    for key, value in defaults.items():
        schema["required"].remove(key)
        schema["properties"][key]["default"] = value
    return schema


def profile_build():
    library = {"oneOf": [{**TEXT, "not": {"pattern": "/"}}, describe({"model": str})]}
    include = describe(FORCED_INCLUDE)
    include["properties"]["when_exists"] = PROJECT_FILE
    return with_defaults(structure({
        "target": TEXT,
        "source_inventory": {"enum": ["tracked", "target"]},
        "libraries": {"type": "array", "minItems": 1, "items": library},
        "source_macros": describe([str]),
        "include_dirs": describe([str]), "forced_include": include, "undefines": describe([str]),
    }, optional=("source_inventory", "forced_include")), BUILD_DEFAULTS)


def config_schema(name, spec):
    # The on-disk configuration precedes model extraction and shared scope expansion.
    fields = {"scope": TEXT, "coverage": TEXT}
    fields["coverage_set"] = {"type": "string", "pattern": f"^{IDENTIFIER}$"}
    fields.update({key: describe(value) for key, value in spec.schema.items()})
    if spec.models:
        # Project model descriptions may include tool-specific metadata.
        required = ["path", "reason"]
        if name in {"cppcheck", "coccicheck"}:
            required.append("name")
        fields["models"] = {"type": "array", "items": {
            "type": "object", "required": required,
            "properties": {"path": TEXT, "reason": TEXT, "name": TEXT}}}
    if name == "coccicheck":
        fields["models"]["items"]["properties"]["name"] = {"enum": ["macros", "iterators"]}
    if "external_diagnostics" in fields:
        fields["external_diagnostics"]["items"]["properties"]["origin"] = {"enum": list(ORIGINS)}
    if name == "csa":
        fields["checkers"].update(minItems=1, uniqueItems=True)
    if name == "clang-tidy":
        fields["checks"].update(minItems=1, uniqueItems=True)
        fields["compiler_warnings"]["items"]["properties"]["file"] = PROJECT_FILE
        macro = fields["macro_exceptions"]["items"]
        macro["properties"].update(origin={"enum": ["kernel", "project"]}, file=PROJECT_FILE,
                                   macro={"type": "string", "pattern": "^[a-zA-Z_][a-zA-Z_0-9]*$"})
        macro["anyOf"] = [{"properties": {"id": {"const": ASSIGNMENT}}}, {"required": ["source_pattern"]}]
        fields["string_compare_functions"].update(uniqueItems=True,
                                                  items={"type": "string", "pattern": "^[a-zA-Z_][a-zA-Z_0-9]*$"})
        fields["checked_functions"].update(uniqueItems=True, items={**TEXT, "not": {"pattern": ";"}})
    if name == "cppcheck":
        fields["enabled"].update(items={"enum": list(CATEGORIES)}, contains={"const": "missingInclude"},
                                 uniqueItems=True)
        advisory = fields["advisories"]["items"]
        advisory["oneOf"] = [{"required": [key]} for key in ("file", "dependency_header")]
        advisory["properties"]["file"] = PROJECT_FILE
        advisory["properties"]["dependency_header"] = {
            "type": "string", "pattern": r"^(?!.*(?:^|/)\.{1,2}/)(?!/)(?!.*//)[A-Za-z0-9_./-]+\.h$"}
        advisory["properties"]["profiles"].update(minItems=1, uniqueItems=True)
        profiles = fields["profiles"]
        profiles["items"]["properties"]["name"] = {"type": "string", "pattern": f"^{IDENTIFIER}$"}
        profiles["minItems"] = 1
        profiles["items"]["properties"]["roots"].update(minItems=1, uniqueItems=True)
        profiles["items"]["properties"]["build"] = profile_build()
        profiles["items"]["required"].append("build")
        with_defaults(profiles["items"], PROFILE_DEFAULTS)
        fields["check_level"] = {"enum": ["reduced", "normal", "exhaustive"]}
    schema = structure(fields, optional=("models", "coverage_set"))
    with_defaults(schema, spec.defaults)
    return {"$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": f"OSA-K {name} configuration v1", **schema}


def schemas():
    for name, analyzer in ANALYZERS.items():
        yield HERE / f"{name}.schema.json", config_schema(name, analyzer.policy())


if __name__ == "__main__":
    for path, data in schemas():
        path.write_text(json.dumps(data, indent=2) + "\n")
