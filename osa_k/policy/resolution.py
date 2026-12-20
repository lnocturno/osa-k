"""Load project policy from the project checkout and inspect the selected source tree."""

import hashlib
import json
import os
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from osa_k.integration.scope import Scope
from osa_k.policy import includes
from osa_k.project import discover
from osa_k.registry import ANALYZERS


@dataclass(frozen=True)
class ResolvedPolicy:
    """One validated configuration for a single tool in one invocation."""

    name: str
    root: Path
    path: Path
    rules: dict
    settings: dict

    @cached_property
    def scope(self):
        return Scope(self.root, self.rules)

    @property
    def models(self):
        return tuple(str(self.root / item["path"]) for item in self.settings["models"])

    def headers(self, source=None, target=None):
        return includes.matching(self.settings.get("includes", ()), self.root, source, target)

    def model_hashes(self):
        names = {item["path"] for item in self.settings["models"]}
        names.update(self.settings.get("model_sources", ()))
        for header in self.headers():
            name = header["path"]
            path = self.root / name
            if not path.resolve().is_relative_to(self.root) or not path.is_file():
                field = ANALYZERS[self.name].includes
                raise ValueError(f"{field}: expected a regular file inside the project: {path}")
            names.add(name)
        return {name: hashlib.sha256((self.root / name).read_bytes()).hexdigest()
                for name in sorted(names)}

    def fingerprint(self, hashes):
        payload = [self.name, str(self.path), self.rules, self.settings, hashes,
                   self.scope.excluded, self.scope.submodules]
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def verify(self, expected):
        actual = self.fingerprint(self.model_hashes())
        if expected is not None and actual != expected:
            raise ValueError(f"{self.name}: configuration or models changed after planning")
        return actual


def resolve(name, root, project=None, *, target=None):
    project = project or discover(root)
    path = project.paths.policy(name)
    analyzer = ANALYZERS[name]
    rules, settings = analyzer.policy().read(project, path)
    resolved = ResolvedPolicy(name, root, path, rules, settings)
    if invalid := resolved.scope.invalid_roots():
        raise ValueError("Expected source directories inside the project: " + ", ".join(map(str, invalid)))
    if headers := project.spec.includes.get(analyzer.includes):
        settings["includes"] = list(includes.activate(headers, resolved.scope, target))
    return resolved


def validate_references(name, root, project=None):
    resolve(name, root, project).model_hashes()


def describe(name, root, project=None):
    resolved = resolve(name, root, project)
    result = describe_resolved(resolved, resolved.model_hashes())
    if inventory := ANALYZERS[name].policy().inventory:
        result["inline_exceptions"] = inventory(resolved)
    return result


def scope_variables(policy):
    variables = {rule["unless_env"].split("=", 1)[0]
                 for rule in policy["exclude_directories"] if rule["unless_env"]}
    if policy["extra_exclusions_env"]:
        variables.add(policy["extra_exclusions_env"])
    return variables


def describe_resolved(resolved, hashes):
    """Describe configuration without assuming a checkout is the analyzed snapshot."""
    name, policy = resolved.name, resolved.rules
    analyzer = ANALYZERS[name].policy()
    variables = scope_variables(policy)
    result = {
        "analyzer": name,
        "policy_file": str(resolved.path),
        "configured_policy": policy,
        "tool_setup": analyzer.describe(resolved.settings),
        "effective_excluded_directories": resolved.scope.excluded,
        "scope_environment": {variable: os.environ.get(variable) for variable in sorted(variables)},
        "native_files_sha256": hashes,
        "configuration_sha256": resolved.fingerprint(hashes),
    }
    result["project"] = resolved.settings["registration"]
    if headers := resolved.settings.get("includes"):
        result["tool_setup"][ANALYZERS[name].includes] = headers
    if analyzer.native_config:
        result["generated_native_config"] = analyzer.native_config(policy)
    return result
