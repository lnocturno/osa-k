"""Project choices for Coccinelle checks."""

import re

from osa_k.policy.schema import validate_paths
from .source import parser_text, single_definition

SCHEMA = {
    "source_macros": [{"file": str, "name": str, "reason": str}],
    "skip_non_report_rules": bool,
    "macro_definition_errors": {"enabled": bool, "reason": str},
}


def validate(path, rules, settings, project):
    root = project.paths.root
    definitions = {}
    files = set()
    for item in rules["source_macros"]:
        name, file = item["name"], item["file"]
        validate_paths(path, [file])
        if name in definitions or not re.fullmatch(r"[a-zA-Z_]\w*", name, re.ASCII):
            raise ValueError(f"{path}: invalid or repeated source macro: {name}")
        source = root / file
        if not source.is_file() or source.resolve() != source:
            raise ValueError(f"{path}: expected a regular project file: {file}")
        definitions[name] = parser_text(single_definition(root, item)["definition"])
        files.add(file)
    settings["model_sources"] = sorted(files)
    settings["source_definitions"] = list(definitions.values())
