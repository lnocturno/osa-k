"""Configure CSA and run one native check per command."""

from functools import partial
import plistlib
import time
from pathlib import Path

from osa_k.analyzers.clang_common import execution
from osa_k.analyzers.clang_common.findings import capture
from osa_k.analyzers.clang_common.lifecycle import run
from osa_k.analyzers.clang_common.policy import classify_anchors, classify_headers
from osa_k.runtime.files import write_record
from osa_k.runtime.process import executable_path

from . import commands
from .diagnostics import classify, findings
from .exceptions import inventory
from .report import summary
from .self_test import self_test


def check(ctx, index, entry, directory, clang, options, cancelled):
    prefix = directory / f"{index:05d}"
    record_path, log_path, plist = (
        prefix.with_suffix(suffix) for suffix in (".json", ".log", ".plist")
    )
    command = commands.analyze(clang, entry, options, plist)
    record = dict(
        entry,
        index=index,
        state="started",
        status=None,
        command=command,
        log=str(log_path),
        plist=str(plist),
        findings=[],
        failures=[],
    )
    write_record(record_path, record)
    began = time.monotonic()
    try:
        record["status"] = execution.invoke(ctx, command, entry["directory"], log_path, cancelled)
        log = log_path.read_text(errors="replace")
        if record["status"]:
            raise ValueError(f"Clang exited with status {record['status']}")
        record["findings"] = findings(plist, log, Path(entry["directory"]))
        record["state"] = "complete"
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        plistlib.InvalidFileException,
    ) as error:
        record["state"] = "failed"
        record["failures"] = [str(error)]
    finally:
        record["seconds"] = round(time.monotonic() - began, 3)
        write_record(record_path, record)
    return record


def prepare(ctx, directory, result):
    clang = executable_path(ctx.executable)
    if not clang:
        raise ValueError("Clang is unavailable; set CSA_CLANG or install clang")
    policy = ctx.rules
    options = commands.analyzer_options(policy)
    # Retain the effective native checker list, not just configured families.
    with (directory / "checkers.log").open("w") as stream:
        status = ctx.process.run(
            commands.list_checkers(clang, options, directory),
            stdout=stream,
            stderr=stream,
        ).returncode
    enabled = set((directory / "checkers.log").read_text().splitlines())
    missing = [family for family in policy["checkers"]
               if not any(name == family or name.startswith(family + ".") for name in enabled)]
    if status or missing or "unix.Malloc" not in enabled:
        raise ValueError("CSA checker configuration is unavailable; see checkers.log")
    result["self_test"] = self_test(ctx, directory, clang, options)
    result["checkers"] = policy["checkers"]
    result["enabled_checkers"] = sorted(name for name in enabled if "." in name and " " not in name)

    def worker(index, entry, stop):
        return check(ctx, index, entry, directory / "inputs", clang, options, stop)

    return worker, partial(inventory, enabled=enabled)


def finish(ctx, result, records):
    entries = result["source_exceptions"]
    classify(records, ctx.rules, entries, ctx.root)
    for entry in entries:
        ctx.findings.source(entry)
    classify_anchors(ctx, records)
    classify_headers(ctx, records)
    capture(ctx, records)
    matched = {
        (entry["file"], entry["comment_line"])
        for record in records
        for row in record["findings"]
        for entry in row.get("matches", [])
    }
    result["unmatched_exceptions"] = [
        entry for entry in entries if (entry["file"], entry["comment_line"]) not in matched
    ]
    return sum(row["disposition"] == "active" for record in records for row in record["findings"])


def execute(ctx, arguments):
    return run(ctx, arguments, label="CSA", prepare=prepare, finish=finish, summary=summary)
