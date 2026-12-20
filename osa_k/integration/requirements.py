"""Project declarations evaluated only for selected tools and compiler actions."""

import re
from typing import NotRequired

from osa_k.policy.schema import validate, validate_paths
from osa_k.runtime.process import executable_path


class MissingDependency(ValueError):
    def __init__(self, name, detail):
        super().__init__(f"Required project dependency {name}: {detail}")
        self.name = name


def parse(items, tools, targets):
    from osa_k.registry import ANALYZERS

    validate(items, [dict], "requirements")
    for item in items:
        if "header" in item:
            fields = dict(analyzers=[str], header=str, targets=[str], source_roots=NotRequired[[str]])
        else:
            fields = dict(analyzers=[str], executable=str)
        validate(item, fields, "requirement")
        for key in ("analyzers", "targets", "source_roots"):
            if key in item and (not item[key] or len(item[key]) != len(set(item[key]))):
                raise ValueError(f"Requirement {key} must be nonempty and unique")
        if set(item["analyzers"]) - set(tools):
            raise ValueError("Requirement references an unconfigured analyzer")
        if "header" in item:
            if (set(item["targets"]) - targets.keys()
                    or any(ANALYZERS[name].family != "compilation" for name in item["analyzers"])):
                raise ValueError("Header requirements need configured compilation targets and analyzers")
            validate_paths("header requirement", [item["header"], *item.get("source_roots", [])])
            if item["header"] == "." or any("\0" in value for value in [item["header"], *item.get("source_roots", [])]):
                raise ValueError("Expected a header name")
        elif not re.fullmatch(r"[a-zA-Z0-9_+][a-zA-Z0-9_.+-]*", item["executable"]):
            raise ValueError("Expected a project executable name")
    return tuple(items)


def selected(project, tool, targets):
    for item in project.spec.requirements:
        if tool not in item["analyzers"]:
            continue
        if "targets" not in item or "all" in targets or set(item["targets"]).intersection(targets):
            yield item


def executable_names(project, check):
    items = selected(project, check.tool, check.compilation.targets.values())
    return sorted({item["executable"] for item in items if "executable" in item})


def executables(project, check, environment):
    paths = {name: executable_path(name, environment) for name in executable_names(project, check)}
    for name, path in paths.items():
        if not path:
            raise MissingDependency(name, "executable not found")
    return paths


def headers(ctx, commands):
    for item in selected(ctx.project, ctx.policy.name, ctx.compilation.targets.values()):
        if "header" not in item:
            continue
        roots = [ctx.root / root for root in item.get("source_roots", ["."])]
        for command in commands:
            if command.target not in item["targets"] or not any(command.source.is_relative_to(r) for r in roots):
                continue
            name = item["header"]
            path = ctx.header_search.find(command, name)
            if path is None:
                raise MissingDependency(name, f"not found for {command.source} ({command.target})")
            ctx.header_search.required.setdefault(command, set()).add(name)
            real = path.resolve()
            ctx.sources.input_sha256[f"header/{real}"] = ctx.header_search.digests[real]
