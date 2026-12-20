"""Typed contracts for one analyzer and its policy hooks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from osa_k.policy.models import take_models
from osa_k.policy.schema import fill_defaults, validate, validate_groups

if TYPE_CHECKING:
    from osa_k.execution.selection import Selection
    from osa_k.execution.context import AnalysisContext
    from osa_k.policy.resolution import ResolvedPolicy
    from osa_k.project import Project
    from osa_k.reporting.result import AnalysisResult


class Checker(Protocol):
    def __call__(self, ctx: AnalysisContext, tool: str, arguments: list[str], *,
                 directory: Path, probe: bool) -> int: ...


def default_setup(settings):
    return {"models": settings["models"]}


@dataclass(frozen=True)
class PolicySpec:
    schema: dict = field(default_factory=dict)
    validate: Callable[[Path, dict, dict, Project], None] | None = None
    inventory: Callable[[ResolvedPolicy], list] | None = None
    configure: Callable[[Path, dict, list], dict] | None = None
    describe: Callable[[dict], dict] = default_setup
    native_config: Callable[[dict], str] | None = None
    models: bool = False
    defaults: dict = field(default_factory=dict)

    def read(self, project, path):
        shared, data = project.policy_data(path)
        groups = data.pop("required_coverage", [])
        validate_groups(groups)
        fill_defaults(data, self.defaults)
        models = take_models(data, path) if self.models else []
        settings = {"registration": project.registration, "models": models}
        if self.configure:
            settings.update(self.configure(path, data, models))
        validate(data, {"coverage": str, **self.schema}, str(path))
        rules = {**shared, **data, "required_coverage": groups}
        if self.validate:
            self.validate(path, rules, settings, project)
        return rules, settings


@dataclass(frozen=True)
class AnalyzerSpec:
    name: str
    execute: Callable[[AnalysisContext, Selection], AnalysisResult]
    family: str
    policy: PolicySpec = field(default_factory=PolicySpec)
    profiles: Callable[[Project, ResolvedPolicy, Selection], dict] | None = None
    checker: Checker | None = None
    includes: str = ""
    check_version: Callable[[str], None] | None = None
    binary: str = ""
    override: str = ""
    locate: Callable | None = None
    executables: tuple[str, ...] = ()
    resources: tuple[str, ...] = ()
    python: tuple[str, ...] = ()
    probe: Callable | None = None
    extra_probes: tuple[str, ...] = ()
    selectors: tuple[str, ...] = ("full",)
    coverage_units: tuple[str, ...] = ("translation_unit",)

    def __post_init__(self):
        if (self.family not in {"source", "compilation", "kbuild"}
                or (self.family == "compilation") != bool(self.profiles)
                or (self.family == "kbuild") != bool(self.checker)):
            raise ValueError(f"Inconsistent input contract for {self.name}")

    def executable(self, env):
        if self.locate:
            return str(self.locate(env).absolute())
        default = self.binary or self.name
        return env.get(self.override, default) if self.override else default

    def operations(self, ops, *, supplied=False):
        if self.family == "kbuild":
            operation = "kbuild_check"
        elif self.family == "compilation" and not supplied:
            operation = "compile_commands"
        else:
            return []
        return (["build_context"] if "build_context" in ops.commands else []) + [operation]

    def requirements(self, ops):
        return {
            "binary": self.binary or self.name, "override": self.override or None,
            "executables": ("git", *self.executables), "python": self.python,
            "resources": self.resources, "operations": self.operations(ops),
            "operations_with_database": self.operations(ops, supplied=True),
        }
