"""Static project registration. Discovery never imports project Python."""

from dataclasses import dataclass, field, replace
from pathlib import Path
import re

from osa_k.policy import includes
from osa_k.policy.schema import IDENTIFIER, validate, validate_paths
from osa_k.registry import ANALYZERS
from . import requirements
from .coverage import source_targets
from .ops import ProjectOps

DEFAULT_DIRECTORY = Path("scripts/analyzers")
FIELDS = {"name": str, "modules": [str],
          "build_variables": [str], "analyzers": [str]}


@dataclass(frozen=True)
class ProjectPaths:
    root: Path
    config_dir: Path

    @classmethod
    def resolve(cls, root, config_dir=None):
        root = root.resolve()
        directory = (root / (DEFAULT_DIRECTORY if config_dir is None else config_dir)).resolve()
        if not directory.is_dir():
            raise ValueError(f"Missing project configuration directory: {directory}")
        if not (directory / "project.json").is_file():
            raise ValueError(f"Missing project manifest: {directory / 'project.json'}")
        return cls(root, directory)

    @property
    def manifest(self):
        return self.config_dir / "project.json"

    def policy(self, tool):
        return self.config_dir / tool / "config.json"


@dataclass(frozen=True)
class Manifest:
    name: str
    modules: tuple[str, ...] = (".",)
    build_variables: tuple = ()
    tools: tuple = ()
    requirements: tuple = ()
    includes: dict = field(default_factory=dict)


def project_fields(paths, registration):
    if "name" not in registration:
        raise ValueError(f"{paths.manifest}: missing project name")
    for key, schema in FIELDS.items():
        if key in registration:
            validate(registration[key], schema, key)
            if isinstance(schema, list) and len(set(registration[key])) != len(registration[key]):
                raise ValueError(f"{key}: expected unique values")
    name = registration["name"]
    if not re.fullmatch(IDENTIFIER, name):
        raise ValueError(f"Invalid project name: {name!r}")
    modules = registration.get("modules", ["."])
    validate_paths("modules", modules)
    if not modules:
        raise ValueError("Expected at least one Kbuild module directory")
    variables = registration.get("build_variables", [])
    if not all(key.isascii() and key.isidentifier() for key in variables):
        raise ValueError("Invalid build_variables")
    return name, modules, variables


def configured_analyzers(paths, registration):
    if not registration.get("analyzers"):
        raise ValueError(f"{paths.manifest}: expected a nonempty analyzers list")
    expected = set(registration["analyzers"])
    if unknown := expected - ANALYZERS.keys():
        raise ValueError(f"{paths.manifest}: unknown analyzers {sorted(unknown)}")
    configured = {path.parent.name for path in paths.config_dir.glob("*/config.json") if path.is_file()}
    if configured != expected:
        raise ValueError(f"{paths.manifest}: missing analyzer configs {sorted(expected - configured)}, "
                         f"undeclared configs {sorted(configured - expected)}")
    return expected


def project_operations(paths, registration, modules):
    ops = (ProjectOps.from_config(paths.root, paths.config_dir, registration["ops"])
           if "ops" in registration else ProjectOps(paths.root))
    if len(modules) > 1 and "kbuild_check" in ops.commands:
        if not any(token.endswith("{module}") for token in ops.commands["kbuild_check"]["command"]):
            raise ValueError("Multiple Kbuild modules require a {module} argument")
    if "compile_commands" in ops.commands and "targets" not in registration:
        raise ValueError(f"{paths.manifest}: ProjectOps.compile_commands requires targets")
    if "targets" in registration:
        ops = replace(ops, targets=registration["targets"])
    names = source_targets(ops.commands)
    if len(set(names)) != len(names) or set(names) - ops.targets.keys():
        raise ValueError("Expected distinct declared required_source_targets")
    return ops


def parse(paths, data):
    """Separate registration from shared selection rules in a freshly read document."""
    registration = {key: data.pop(key) for key in (*FIELDS, "ops", "targets", "requirements") if key in data}
    name, modules, variables = project_fields(paths, registration)
    expected = configured_analyzers(paths, registration)
    if "targets" in registration:
        targets = registration["targets"]
        if (not isinstance(targets, dict) or not targets
                or any(not re.fullmatch(IDENTIFIER, key) or key == "all"
                       or kind not in ("kernel", "userspace") for key, kind in targets.items())):
            raise ValueError(f"{paths.manifest}: invalid compilation targets")
    tools = tuple(name for name in ANALYZERS if name in expected)
    headers = {key: includes.parse(key, data.pop(key), registration.get("targets", {}))
               for key in ("checker_includes", "clang_includes") if key in data}
    dependencies = requirements.parse(registration.get("requirements", []), tools, registration.get("targets", {}))
    manifest = Manifest(name, tuple(modules), build_variables=tuple(variables),
                        tools=tools, includes=headers, requirements=dependencies)
    ops = project_operations(paths, registration, modules)
    return manifest, ops, {**registration, "ops_sha256": ops.digest}
