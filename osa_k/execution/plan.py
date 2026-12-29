"""Resolve each check and its build requirements before starting ProjectOps."""

from dataclasses import dataclass
import subprocess

from osa_k import SCHEMA_VERSION
from osa_k.compilation.request import Compilation
from osa_k.integration.coverage import source_targets
from osa_k.policy import resolution as policy
from osa_k.registry import ANALYZERS
from .selection import Selection


@dataclass(frozen=True)
class CheckPlan:
    resolved: policy.ResolvedPolicy
    hashes: dict[str, str]
    selection: Selection
    compilation: Compilation

    @property
    def tool(self):
        return self.resolved.name

    @classmethod
    def prepare(cls, project, name, inputs, database=None, manifest=None):
        root = project.paths.root
        selection = inputs.normalized(root).validate(ANALYZERS[name])
        resolved = policy.resolve(name, root, project, target=selection.scope)
        select = ANALYZERS[name].profiles
        profiles = select(project, resolved, selection) if select else {}
        if profiles and database and not manifest:
            if len(project.ops.targets) > 1:
                raise ValueError("Multiple build targets require --compile-manifest with --compile-commands")
            if selection.record() == {"mode": "full"} and source_targets(project.ops.commands):
                raise ValueError("Required sources need --compile-manifest with --compile-commands")
        return cls(resolved, resolved.model_hashes(), selection,
                   Compilation.select(profiles, database, manifest))

    def operations(self, project):
        spec = ANALYZERS[self.tool]
        if spec.family == "compilation" and not self.compilation.targets:
            return []
        return spec.operations(project.ops, supplied=bool(self.compilation.database))

    def inputs(self, shared=None, manifest=None):
        if shared and self.compilation.needs_export:
            return self.compilation.reuse(shared, manifest)
        return self.compilation


@dataclass(frozen=True)
class RunPlan:
    checks: list[CheckPlan]
    errors: dict[str, str]

    @classmethod
    def prepare(cls, project, tools, inputs, database, manifest=None):
        checks, errors = [], {}
        for name in tools:
            try:
                checks.append(CheckPlan.prepare(project, name, inputs, database, manifest))
            except (OSError, ValueError, subprocess.CalledProcessError) as error:
                errors[name] = str(error)
        return cls(checks, errors)

    @property
    def records_compilation(self):
        return bool(self.consumers or any(check.compilation.manifest for check in self.checks))

    def describe(self, project):
        rows = {}
        for check in self.checks:
            spec = ANALYZERS[check.tool]
            inputs = check.compilation
            operations = check.operations(project)
            for name in operations:
                project.ops.require(name)
            rows[check.tool] = dict(description=spec.description, family=spec.family,
                                    selection=check.selection.record(),
                                    targets=inputs.targets, operations=operations,
                                    coverage_units=spec.coverage_units, max_jobs=spec.max_jobs)
        if self.errors:
            raise ValueError(", ".join(f"{key}: {value}" for key, value in self.errors.items()))
        return dict(schema_version=SCHEMA_VERSION, project=project.spec.name, checks=rows,
                    export_scope=self.export_scope, consumers=sorted(self.consumers))

    @property
    def consumers(self):
        return {check.tool for check in self.checks if check.compilation.needs_export}

    @property
    def export_scope(self):
        scopes = {target for check in self.checks if check.compilation.needs_export
                  for target in check.compilation.targets.values()}
        if not scopes:
            return None
        return next(iter(scopes)) if len(scopes) == 1 else "all"

    @property
    def builds(self):
        return self.consumers | {check.tool for check in self.checks if ANALYZERS[check.tool].family == "kbuild"}
