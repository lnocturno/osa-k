"""One owner for ordered compiler actions, database bytes and provenance."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from osa_k import SCHEMA_VERSION
from osa_k.runtime.process import Interrupted
from osa_k.runtime.files import output_directory, write_record
from osa_k.policy.schema import unique_object
from .command import project_entry
from .database import parse_entries
from .manifest import binding_digest, describe, revision, validate_manifest


def collect(project, scope, database, log):
    from osa_k.reporting.metadata import CHECKOUT

    ops = project.ops
    producer = dict(project=revision(ops.root), kit=revision(CHECKOUT), config_sha256=ops.digest,
                    metadata=ops.metadata,
                    variables={key: ops.environment.get(key)
                               for key in project.spec.build_variables})
    with tempfile.TemporaryDirectory(dir=database.parent) as temp:
        output = Path(temp) / "actions.json"
        ops.compile_commands(scope=scope, output=output, log=log)
        for file in (output, log):
            if not file.is_file(follow_symlinks=False):
                raise ValueError(f"Missing regular compilation output: {file}")
        record = json.loads(output.read_bytes(), object_pairs_hook=unique_object)
    if (not isinstance(record, dict) or set(record) != {"commands", "scope"}
            or record["scope"] != scope or not isinstance(record["commands"], list)):
        raise ValueError(f"Expected ordered compiler actions for {scope}")
    rows, labels = [], []
    for item in record["commands"]:
        if not isinstance(item, dict) or set(item) != {"entry", "target"}:
            raise ValueError("Expected a target and entry for every compiler action")
        rows.append(project_entry(item["entry"]))
        labels.append(item["target"])
    producer["required_sources"] = ops.resolved_sources()
    entries = parse_entries(rows, output)
    for command in entries:
        command.validate()
    data = (json.dumps(rows, indent=2) + "\n").encode()
    result = describe(data, entries, ops.targets, scope, labels, ops.root)
    database.write_bytes(data)
    return dict(result, producer=producer)


def publish_log(source, destination, *, required):
    """Keep the original ProjectOps bytes, even when the build failed."""
    if not source.is_file(follow_symlinks=False):
        if required:
            raise ValueError(f"Expected a regular compilation log: {source}")
        return
    with tempfile.TemporaryDirectory(prefix=".osa-k-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "build.log"
        shutil.copyfile(source, staged)
        staged.replace(destination)


def publish_database(project, scope, destination, *, build_log=None):
    """Keep the caller's last good database until all export checks pass."""
    if build_log is None:
        log = output_directory(project.paths.root, "compilation") / "build.log"
    else:
        log = build_log
    print(f"Compilation export log: {log}", file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory(prefix=".osa-k-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "compile_commands.json"
        source = Path(temporary) / "build.log" if build_log else log
        result = None
        try:
            result = collect(project, scope, staged, source)
        finally:
            if build_log is not None:
                publish_log(source, build_log, required=result is not None)
        record = manifest_record(project, destination, result, log)
        staged.replace(destination)
    return record


def manifest_record(project, database, result, log):
    record = dict(result, schema_version=SCHEMA_VERSION, project=project.spec.name,
                  database=str(database), build_log=str(log))
    record["binding_sha256"] = binding_digest(record)
    return validate_manifest(record, project.spec.name)


def shared_export(directory, project, consumers, scope):
    """Retain the database once even for a single consumer."""
    directory.mkdir()
    database = directory / "compile_commands.json"
    log = directory / "build.log"
    manifest = directory / "export.json"
    record = {"project": project.spec.name, "consumers": sorted(consumers),
               "state": "started", "database": str(database)}
    write_record(manifest, record)
    print(f"Shared compiler export: {manifest}", flush=True)
    try:
        result = collect(project, scope, database, log)
        record.update(manifest_record(project, database, result, log))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        record.update(state="incomplete", error=str(error))
        raise
    except (Interrupted, KeyboardInterrupt):
        record.update(state="interrupted")
        raise
    finally:
        write_record(manifest, record)
        from osa_k.reporting.reports import build_diagnostics
        if log.is_file(follow_symlinks=False):
            for message in build_diagnostics(log, failed=record["state"] != "complete"):
                print(message, file=sys.stderr)
    return database, manifest
