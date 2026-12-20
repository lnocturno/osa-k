"""Discover the source checkout and combine project scopes with analyzer policies."""

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from osa_k.integration import manifest
from osa_k.runtime.process import ToolError, required_tool
from osa_k.integration.ops import ProjectOps
from osa_k.integration.scope import Scope
from osa_k.policy.schema import unique_object, validate, validate_selection


def read(path):
    data = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected an object")
    return data


@dataclass(frozen=True)
class Project:
    paths: manifest.ProjectPaths
    rules: dict
    spec: manifest.Manifest
    ops: ProjectOps
    registration: dict

    def select(self, tool):
        if tool == "all":
            return self.spec.tools
        if tool not in self.spec.tools:
            raise ValueError(f"{self.spec.name} has no configuration for {tool}")
        return (tool,)

    def protected_roots(self):
        """Keep report creation from supplying inputs to any later check."""
        roots = {name for paths in self.rules["scopes"].values() for name in paths}
        policy = dict(self.rules, source_roots=roots)
        try:
            scope = Scope(self.paths.root, policy)
        except ValueError:
            # Keep the planning error reportable. Invalid extra exclusions
            # cannot authorize creating an otherwise protected directory.
            scope = Scope(self.paths.root, dict(policy, extra_exclusions_env=""))
        return scope.invalid_roots()

    def policy_data(self, path):
        common = self.rules.copy()
        scopes = common.pop("scopes")
        data = read(path)
        scope = data.pop("scope", None)
        if not isinstance(scope, str) or scope not in scopes:
            raise ValueError(f"{path}: invalid scope {scope!r}")
        if common.keys() & data.keys() or "source_roots" in data:
            raise ValueError(f"{path}: cannot override shared policy fields")
        groups = common.pop("source_groups")
        required = data.pop("required_coverage", [])
        validate(required, [str], f"{path}: required_coverage")
        if len(required) != len(set(required)):
            raise ValueError(f"{path}: duplicate required coverage group")
        if unknown := set(required) - groups.keys():
            raise ValueError(f"{path}: unknown coverage groups: {sorted(unknown)}")
        common["required_coverage"] = {name: groups[name] for name in required}
        common["source_roots"] = scopes[scope]
        return common, data


def repository(path):
    git = required_tool("git")
    try:
        result = subprocess.run(
            [git, "-C", str(path), "rev-parse", "--show-toplevel"],
            text=True, capture_output=True,
        )
    except OSError as error:
        raise ToolError("git", error) from error
    if result.returncode:
        raise ValueError(f"{path} is not a Git worktree")
    return Path(result.stdout.rstrip("\n")).resolve()


def discover(root, name=None, *, config_dir=None):
    paths = manifest.ProjectPaths.resolve(root, config_dir)
    common = read(paths.manifest)
    spec, ops, registration = manifest.parse(paths, common)
    validate_selection(paths.manifest, common)
    if name is not None and name != spec.name:
        raise ValueError(f"Expected project {name!r}, found {spec.name!r}")
    return Project(paths, common, spec, ops, registration)
