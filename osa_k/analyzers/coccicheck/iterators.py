"""Expand current iterator definitions without native opaque iterator hints."""

import functools
import json
import re
import subprocess

from osa_k.policy.schema import unique_object, validate, validate_paths
from osa_k.runtime.process import executable_path
from .source import parser_text, single_definition


def catalog_entries(pairs):
    # Match the project-relative names used to schedule definition files before consumers.
    return unique_object((path.removeprefix("./"), names) for path, names in pairs)


@functools.cache
def definitions(root, catalog):
    result = []
    entries = json.loads(catalog.read_text(), object_pairs_hook=catalog_entries)
    if not isinstance(entries, dict):
        raise ValueError(f"{catalog}: expected an object mapping source paths to iterator names")
    validate_paths(catalog, entries)
    for path, names in entries.items():
        validate(names, [str], f"{catalog}.{path}")
        for name in names:
            entry = single_definition(root, dict(file=path, name=name))
            if entry["parameters"] is None:
                raise ValueError(f"Expected a function-like iterator: {path}: {name}")
            result.append(entry)
    return result


@functools.cache
def models(root, catalog, run):
    entries = definitions(root, catalog)
    if not entries:
        return []
    cpp = executable_path("cpp")
    if not cpp:
        raise ValueError("Coccinelle iterator models require cpp")
    source = "\n".join(parser_text(entry["definition"]) for entry in entries) + "\n"
    for index, entry in enumerate(entries):
        # Both GNU named variadics and standard ellipses need a concrete probe argument.
        arguments = re.sub(r"(\w+)?\s*\.\.\.$", lambda m: m[1] or "osa_k_arg",
                           entry["parameters"].strip())
        source += f"OSA_K_COCCI_BEGIN_{index}\n{entry['name']}({arguments})\n"
    source += "OSA_K_COCCI_END\n"
    expanded = run([cpp, "-P", "-undef", "-nostdinc", "-"], input=source.encode(),
                   stdout=subprocess.PIPE, check=True).stdout.decode()
    result = []
    for index, entry in enumerate(entries):
        match = re.search(r"OSA_K_COCCI_BEGIN_" + str(index)
                          + r"\n(.*?)(?=OSA_K_COCCI_BEGIN_|OSA_K_COCCI_END)", expanded, re.S)
        if not match:
            raise ValueError(f"Missing preprocessed iterator: {entry['name']}")
        body = match[1].strip()
        if "..." in entry["parameters"]:
            # Preserve GNU comma swallowing for both empty and nonempty calls.
            body = parser_text(entry["body"])
        result.append(dict(entry, expansion=body))
    return result


def native_definitions(ctx):
    # The native GNU-extension annotation prevents opaque iterator inference.
    # Unlike a helper macro, it disappears before parser recovery can split a
    # function at an unindented declaration and lose its body.
    lines = []
    for entry in models(ctx.root, ctx.root / ctx.settings["files"].get("iterators"), ctx.process.run):
        lines.append(f"#define {entry['name']}({entry['parameters']}) "
                     f"__extension__ {entry['expansion']}")
    return "\n".join(lines) + "\n"
