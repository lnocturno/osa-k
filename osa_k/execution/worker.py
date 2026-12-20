"""Versioned requests shared by managed analyzer and per-file checker processes."""

import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import NotRequired

from osa_k.compilation.request import Compilation
from osa_k.policy.schema import unique_object, validate
from osa_k.project import discover
from osa_k.registry import ANALYZERS
from osa_k.runtime.files import write_record

from .selection import Selection
from .context import AnalysisContext, execute_driver

ENTRY = Path(__file__).resolve().parents[1] / "__main__.py"
REQUEST_VERSION = 1
COMMON = {"version": int, "kind": str, "project": str, "root": str, "config_dir": str,
          "analyzer": str, "configuration_sha256": str, "jobs": int}
DRIVER = {"selection": dict, "compilation": dict, "binary": NotRequired[str]}
CHECKER = {"records": str, "probe": bool, "binary": str}


def command(kind, request):
    return [sys.executable, "-B", str(ENTRY), kind, "--request", str(request)]


def write_request(path, kind, project, policy, jobs, **fields):
    data = dict(version=REQUEST_VERSION, kind=kind, project=project.spec.name, root=str(project.paths.root),
                config_dir=str(project.paths.config_dir), analyzer=policy.name, jobs=jobs, **fields)
    write_record(path, data)


def write_driver(path, project, check, jobs, compilation, binary):
    fields = {"binary": binary} if binary is not None else {}
    write_request(path, "_driver", project, check.resolved, jobs, selection=check.selection.record(),
                  compilation=asdict(compilation), **fields,
                  configuration_sha256=check.resolved.fingerprint(check.hashes))


def checker_command(ctx, directory, *, probe=False):
    request = directory / "checker.request"
    write_request(request, "_check", ctx.project, ctx.policy, ctx.jobs, records=str(directory),
                  probe=probe, binary=ctx.binary, configuration_sha256=ctx.configuration_sha256)
    return command("_check", request)


def read_request(path, kind):
    data = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    validate(data, {**COMMON, **(DRIVER if kind == "_driver" else CHECKER)}, str(path))
    if (kind not in {"_check", "_driver"} or data["analyzer"] not in ANALYZERS
            or (kind == "_check" and Path(data["records"]) != path.parent)
            or (kind == "_driver" and "binary" not in data and not ANALYZERS[data["analyzer"]].checker)
            or ("binary" in data and not Path(data["binary"]).is_absolute())
            or data["version"] != REQUEST_VERSION or data["kind"] != kind or data["jobs"] < 1
            or not Path(data["root"]).is_absolute() or not Path(data["config_dir"]).is_absolute()):
        raise ValueError(f"Invalid {kind} request: {path}")
    return data


def dispatch(kind, argv):
    if len(argv) < 2 or argv[0] != "--request" or (kind == "_driver" and len(argv) != 2):
        raise ValueError(f"Expected {kind} --request FILE")
    path = Path(argv[1]).resolve()
    data = read_request(path, kind)
    project = discover(Path(data["root"]), data["project"], config_dir=data["config_dir"])
    name = data["analyzer"]
    project.select(name)
    options = dict(expected=data["configuration_sha256"], jobs=data["jobs"])
    if kind == "_check":
        check = ANALYZERS[name].checker
        if check is None:
            raise ValueError(f"Invalid checker: {name}")
        ctx = AnalysisContext.create(project, name, binary=data["binary"], **options)
        return check(ctx, name, argv[2:], directory=Path(data["records"]), probe=data["probe"])
    compilation = Compilation.from_record(data["compilation"])
    selection = Selection.read(data["selection"], ANALYZERS[name])
    if selection.normalized(project.paths.root) != selection:
        raise ValueError("Selected file destinations changed after planning")
    return execute_driver(project, name, selection, directory=path.parent, compilation=compilation,
                          binary=data.get("binary"), **options)
