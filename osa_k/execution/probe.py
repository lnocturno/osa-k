"""Inspect only the dependencies of the selected checks. Never invoke a build."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from osa_k import SCHEMA_VERSION
from osa_k.integration import requirements
from osa_k.integration.coverage import check_target_inputs, source_targets, validate_sources
from osa_k.reporting.metadata import configuration, probe, tool_assets
from osa_k.registry import ANALYZERS
from osa_k.runtime.process import ToolError, anchor_tool_paths, required_tool
from .context import AnalysisContext
from .plan import CheckPlan
from .selection import inspection_selection


class Metadata:
    def __init__(self, paths, executable, errors):
        self.paths = paths
        self.executable = executable
        self.analyzer = None if any(e["kind"] == "analyzer" for e in errors) else paths[executable]
        self.failed_helpers = {e["name"] for e in errors if e["kind"] == "tool_dependency"}

    def available(self, name):
        return bool(self.paths.get(name)) and name not in self.failed_helpers

    def helper(self, name):
        self.paths[name] = required_tool(name)

    def run(self, command, **kwargs):
        # Record conditional helpers only when a selected rule needs them.
        name = command[0]
        if name != self.analyzer:
            if not self.paths.get(name):
                self.helper(name)
            command = [self.paths[name], *command[1:]]
        kwargs.setdefault("stdout", subprocess.PIPE)
        kwargs.setdefault("stderr", subprocess.PIPE)
        try:
            return subprocess.run(command, timeout=15, **kwargs)
        except (OSError, subprocess.SubprocessError) as error:
            if name == self.analyzer:
                raise ToolError(self.executable, error, kind="analyzer") from error
            raise ToolError(name, error) from error


def issue(kind, state, name, message):
    return dict(kind=kind, state=state, name=name, message=str(message))


def configuration_error(error):
    problem = (issue(error.kind, error.state, error.name, error) if isinstance(error, ToolError)
               else issue("configuration", "invalid", "project", error))
    return dict(schema_version=SCHEMA_VERSION, project=None, analyzers={}, errors=[problem])


def observed(ctx, paths, resources, identity, selection):
    """Fingerprint observed inputs only. This is not a cache validity claim."""
    files = {}
    for path in sorted(set(paths.values()) | set(resources.get("compilers", []))):
        with Path(path).open("rb") as stream:
            files[path] = hashlib.file_digest(stream, "sha256").hexdigest()
    inputs = [ctx.configuration_sha256, selection.record(), paths, files, identity, resources,
              configuration(ctx.project, ctx.policy.name, os.environ), ctx.sources.input_sha256]
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def locate(row, spec, tool, kind):
    paths, errors = row["executables"], row["errors"]
    try:
        paths[tool] = required_tool(tool)
    except ToolError as error:
        paths[tool] = None
        configured = kind == "analyzer" and os.environ.get(spec.override)
        errors.append(issue(kind, "broken" if configured else error.state, tool or spec.name, error))


def probe_tools(row, spec, executable):
    paths, errors = row["executables"], row["errors"]
    for helper in ("git", *spec.executables):
        locate(row, spec, helper, "tool_dependency")
    locate(row, spec, executable, "analyzer")
    for helper in spec.executables:
        if paths[helper]:
            version = probe([paths[helper], "--version"])
            if version["status"] != 0:
                errors.append(issue("tool_dependency", "broken", helper, version["output"] or "Version probe failed"))


def analyzer_identity(spec, name, executable, paths, errors):
    identity = {}
    if paths.get(executable) and not any(e["kind"] == "tool_dependency" for e in errors):
        try:
            env = dict(os.environ)
            if spec.executables:
                anchor_tool_paths(env)
            with tempfile.TemporaryDirectory() as scratch:
                version = probe([paths[executable], "--version"], env=env, cwd=scratch)
            if version["status"] != 0:
                errors.append(issue("analyzer", "broken", name, version["output"] or "Version probe failed"))
            elif spec.check_version:
                spec.check_version(version["output"])
            identity = [version["output"], tool_assets(name, Path(paths[executable]))]
        except (OSError, ValueError) as error:
            errors.append(issue("analyzer", "broken", name, error))
    return identity


def probe_dependencies(project, check, operations, row):
    name = check.tool
    spec = ANALYZERS[name]
    deferred, errors = row["deferred"], row["errors"]
    if "build_context" in operations:
        deferred.append("build_context")
    if "compile_commands" in operations:
        deferred.append("compilation_database")
        deferred.extend("header/" + item["header"] for item in requirements.selected(
            project, name, check.compilation.targets.values()) if "header" in item)
    if spec.family == "kbuild":
        if "build_context" in operations:
            deferred.extend(spec.resources)
        deferred.append("kernel_checker_validation")
    try:
        deferred.extend("operation/" + op for op in project.ops.check_commands(operations))
    except ToolError as error:
        errors.append(issue(error.kind, error.state, error.name, error))
    except (OSError, ValueError) as error:
        errors.append(issue("configuration", "invalid", "ProjectOps", error))
    for dependency in requirements.executable_names(project, check):
        if "build_context" in operations:
            deferred.append("executable/" + dependency)
            continue
        locate(row, spec, dependency, "project_dependency")


def probe_resources(project, check, selection, executable, identity, row):
    name = check.tool
    spec = ANALYZERS[name]
    paths, errors = row["executables"], row["errors"]
    try:
        ctx = AnalysisContext(project, check.resolved, check.resolved.fingerprint(check.hashes),
                              compilation=check.compilation, process=Metadata(paths, executable, errors))
        if spec.probe:
            row["resources"] = spec.probe(ctx, selection)
        if check.compilation.manifest and selection.record() == {"mode": "full"}:
            validate_sources(ctx.sources.required_sources, source_targets(project.ops.commands))
            check_target_inputs(ctx.sources.required_sources, ctx.sources.compilations)
        if not errors:
            row["observed_sha256"] = observed(ctx, paths, row["resources"], identity, selection)
    except requirements.MissingDependency as error:
        errors.append(issue("project_dependency", "missing", error.name, error))
    except ImportError as error:
        errors.append(issue("tool_dependency", "missing", error.name or name, error))
    except ToolError as error:
        errors.append(issue(error.kind, error.state, error.name, error))
    except OSError as error:
        errors.append(issue("resource", "invalid", str(error.filename or name), error))
    except (ValueError, RuntimeError, subprocess.SubprocessError) as error:
        errors.append(issue("resource", "invalid", name, error))


def inspect(project, name, args):
    spec = ANALYZERS[name]
    executable = spec.executable(os.environ)
    paths = {}
    errors, deferred = [], []
    row = dict(executables=paths, operations=[], resources={}, errors=errors,
               deferred=deferred, observed_sha256=None)
    try:
        selection = inspection_selection(spec, args)
        check = CheckPlan.prepare(project, name, selection, args.compile_commands, args.compile_manifest)
        operations = row["operations"] = check.operations(project)
        for operation in operations:
            project.ops.require(operation)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        errors.append(issue("configuration", "invalid", name, error))
        return row

    probe_tools(row, spec, executable)
    identity = analyzer_identity(spec, name, executable, paths, errors)
    probe_dependencies(project, check, operations, row)
    probe_resources(project, check, selection, executable, identity, row)
    return row


def probe_project(project, names, args):
    checks = {name: inspect(project, name, args) for name in names}
    if args.format == "json":
        result = dict(schema_version=SCHEMA_VERSION, project=project.spec.name, analyzers=checks, errors=[])
        print(json.dumps(result, indent=2))
    else:
        for name, row in checks.items():
            state = ", ".join(item["message"] for item in row["errors"]) or "available"
            if row["deferred"]:
                state += " (deferred: " + ", ".join(row["deferred"]) + ")"
            print(f"{name}: {state}")
    return 2 if any(row["errors"] for row in checks.values()) else 0
