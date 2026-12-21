"""Bind the ordered target inventory to the exact compilation database bytes."""

from dataclasses import replace
import hashlib
import json
import re
from pathlib import Path

from osa_k import SCHEMA_VERSION
from osa_k.integration.coverage import check_export_sources
from osa_k.policy.schema import IDENTIFIER, unique_object
from .command import CompileCommand
from .database import parse_database


def revision(root):
    from osa_k.reporting.metadata import clean_worktree, git_probe, worktree_status

    if not (root / ".git").exists():
        return {"commit": None, "clean": False}
    commit = git_probe(root, "rev-parse", "HEAD")
    return {"commit": commit["output"] if commit["status"] == 0 else None,
            "clean": commit["status"] == 0 and clean_worktree(worktree_status(root))}


def check_targets(targets, scope, command_targets, total):
    expected = set(targets) if scope == "all" else {scope}
    if (not isinstance(command_targets, list) or len(command_targets) != total
            or not all(isinstance(name, str) and name in targets for name in command_targets)
            or set(command_targets) != expected):
        raise ValueError(f"Invalid command_targets for {scope}: expected one target per command "
                         f"covering {sorted(expected)}")
    return sum(targets[name] == "kernel" for name in command_targets)


def binding_digest(record):
    """Cover producer-only source identity and ordered target labels during transport."""
    keys = ("project", "scope", "targets", "command_targets", "sha256", "sources", "producer")
    return hashlib.sha256(json.dumps([record[key] for key in keys], sort_keys=True).encode()).hexdigest()


def describe(data, entries, targets, scope, command_targets, root):
    kernel = check_targets(targets, scope, command_targets, len(entries))
    return {
        "scope": scope, "state": "complete", "sha256": hashlib.sha256(data).hexdigest(),
        "total_commands": len(entries), "unique_sources": len({cmd.source for cmd in entries}),
        "kernel_commands": kernel, "userspace_commands": len(entries) - kernel,
        "sources": [cmd.source.relative_to(root).as_posix() for cmd in entries],
        "targets": targets, "command_targets": command_targets,
    }


def validate_producer(info):
    if (not isinstance(info, dict) or set(info) != {
            "project", "kit", "metadata", "variables", "config_sha256", "required_sources"}
            or not isinstance(info["config_sha256"], str) or not re.fullmatch("[0-9a-f]{64}", info["config_sha256"])):
        raise ValueError("Invalid compilation producer")
    for key in ("project", "kit"):
        row = info[key]
        if (not isinstance(row, dict) or set(row) != {"clean", "commit"} or type(row["clean"]) is not bool
                or row["clean"] and not row["commit"]
                or row["commit"] is not None and (not isinstance(row["commit"], str)
                    or not re.fullmatch("[a-f0-9]{40}(?:[a-f0-9]{24})?", row["commit"]))):
            raise ValueError("Invalid producer revision")
    for key in ("variables", "metadata"):
        if not isinstance(info[key], dict) or any(not isinstance(v, str) and not (v is None and key == "variables")
                                                  for v in info[key].values()):
            raise ValueError("Invalid producer build context")


def read_manifest(manifest, project):
    result = json.loads(Path(manifest).read_bytes(), object_pairs_hook=unique_object)
    return validate_manifest(result, project)


def validate_manifest(result, project):
    if (not isinstance(result, dict) or type(result.get("schema_version")) is not int
            or result["schema_version"] != SCHEMA_VERSION or result.get("project") != project
            or not re.fullmatch(IDENTIFIER, project)
            or not all(isinstance(result.get(key), str) and Path(result[key]).is_absolute()
                       for key in ("database", "build_log"))):
        raise ValueError(f"Invalid compilation manifest for {project}")
    targets = result.get("targets")
    scope = result.get("scope")
    if (not isinstance(targets, dict) or not targets or "all" in targets
            or any(not re.fullmatch(IDENTIFIER, k) or v not in ("kernel", "userspace")
                   for k, v in targets.items())
            or not isinstance(scope, str) or scope != "all" and scope not in targets
            or result.get("state") != "complete"
            or not all(type(result.get(key)) is int for key in
                       ("unique_sources", "total_commands", "kernel_commands", "userspace_commands"))
            or not 1 <= result["unique_sources"] <= result["total_commands"]
            or not isinstance(result.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", result["sha256"])):
        raise ValueError("Invalid compilation export metadata")
    total = result["total_commands"]
    kernel = check_targets(targets, scope, result.get("command_targets"), total)
    sources = result.get("sources")
    if (not isinstance(sources, list) or len(sources) != total or
            any(not isinstance(p, str) or not p or Path(p).is_absolute() or ".." in Path(p).parts
                or str(Path(p)) != p or p == "." for p in sources) or len(set(sources)) != result["unique_sources"]):
        raise ValueError("Invalid ordered compilation sources")
    validate_producer(result.get("producer"))
    check_export_sources(result)
    if (result["kernel_commands"] != kernel or result["userspace_commands"] != total - kernel
            or result.get("binding_sha256") != binding_digest(result)):
        raise ValueError("Inconsistent compilation export counts or binding")
    return result


def check_build_variables(expectations, export):
    for expectation in expectations:
        name, separator, value = expectation.partition("=")
        if not separator or not name.isascii() or not name.isidentifier():
            raise ValueError(f"Expected a build variable NAME=VALUE, got {expectation!r}")
        if not export or export["producer"]["variables"].get(name) != value:
            raise ValueError(f"Compilation export does not confirm {name}={value!r}")


def verify_commands(database, manifest, project, scope, *, expect_build=()):
    """Check a transported pair without following the producer's filesystem paths."""
    result = read_manifest(manifest, project)
    raw = database.read_bytes()
    if (scope is not None and scope != result["scope"]) or hashlib.sha256(raw).hexdigest() != result["sha256"]:
        raise ValueError("Compilation export scope or database sha256 mismatch")
    check_build_variables(expect_build, result)
    rows = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(rows, list) or len(rows) != result["total_commands"]:
        raise ValueError("Compilation export action count mismatch")
    for index, row in enumerate(rows):
        try:
            CompileCommand.fields(row)
        except ValueError as error:
            raise ValueError(f"{database}[{index}]: {error}") from error
    return result


def target_digest(labels):
    return hashlib.sha256(json.dumps(labels).encode()).hexdigest()


def manifest_labels(project, result, scope, data, commands, path):
    exported = result.get("scope")
    if exported not in ("all", scope):
        raise ValueError(f"Compilation manifest scope {exported!r} cannot supply {scope}")
    labels = result.get("command_targets")
    if commit := result["producer"]["project"]["commit"]:
        if revision(project.paths.root)["commit"] != commit:
            raise ValueError("Compilation export project revision mismatch")
    if result["producer"]["config_sha256"] != project.ops.digest:
        raise ValueError("Compilation export configuration mismatch")
    expected = describe(data, commands, project.ops.targets, exported, labels, project.paths.root)
    for key, value in expected.items():
        if type(result.get(key)) is not type(value) or result[key] != value:
            raise ValueError(f"Compilation manifest mismatch for {key}: {path}")
    return labels


def bind(project, path, *, manifest=None, scope="all", evidence=None):
    """Check a ProjectOps result or public manifest against the bytes we actually parse."""
    data = Path(path).read_bytes()
    commands = parse_database(data, path)
    targets = project.ops.targets
    result = read_manifest(manifest, project.spec.name) if manifest else None
    if result is None:
        # An external Clang database may have no declared targets.
        target = scope if scope != "all" else next(iter(targets), None)
        if scope == "all" and len(targets) > 1:
            raise ValueError("Multiple build targets require --compile-manifest")
        labels = [target] * len(commands)
    else:
        labels = manifest_labels(project, result, scope, data, commands, path)
    if evidence is not None:
        key = result["scope"] if result is not None else scope
        evidence[f"database/{key}"] = hashlib.sha256(data).hexdigest()
        evidence[f"command_targets/{key}"] = target_digest(labels)
        if result is not None:
            evidence[f"binding/{key}"] = result["binding_sha256"]
    bound = [replace(cmd, target=name) for cmd, name in zip(commands, labels, strict=True)]
    return bound, result["producer"]["required_sources"] if result is not None else {}
