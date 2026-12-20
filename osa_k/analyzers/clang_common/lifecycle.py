"""Coordinate one Clang run from configuration through evidence publication."""

import subprocess
import tempfile
import threading
from pathlib import Path

from osa_k.runtime.files import compress, write_record
from osa_k.reporting.result import AnalysisResult, Coverage

from .compilation import prepare_inputs
from .execution import verify_records, run_workers


def run(ctx, arguments, *, label, prepare, finish, summary):
    """Retain completed diagnostics and fail the run if any action is missing."""
    tool = ctx.policy.name
    cache = ctx.reports.directory / tool
    cache.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="run-", dir=cache))
    record_dir = directory / "inputs"
    record_dir.mkdir()
    manifest = directory / f"{tool}.json"
    failures = []
    result = {
        "state": "started",
        "status": 2,
        "directory": str(directory),
        "selected": [],
        "excluded": [],
        "unconfigured": [],
        "failures": failures,
    }
    write_record(manifest, result)
    findings = 0
    records = []
    cancelled = threading.Event()
    try:
        with ctx.measure("preparation"):
            worker, inventory = prepare(ctx, directory, result)
        with ctx.measure("compilation"):
            selected = prepare_inputs(ctx, tool, result, arguments)
        with ctx.measure("preparation"):
            entries = inventory(ctx.policy, sources=ctx.sources.action_paths.values())
            ctx.sources.inline_exceptions = entries
            result["source_exceptions"] = entries
        ctx.policy.verify(ctx.configuration_sha256)
        write_record(manifest, result)
        print(f"{label}: {len(selected)} commands, {ctx.jobs} workers; {result['context']}", flush=True)
        with ctx.measure("workers"):
            failures.extend(run_workers(worker, selected, ctx.jobs, cancelled, records))
        ctx.timing["workers"].update(jobs=ctx.jobs, tasks=len(records),
                                     slot_seconds=round(sum(row["seconds"] for row in records), 3))
        # A failed sibling cannot discard already validated plist or YAML diagnostics.
        with ctx.measure("assessment"):
            findings = finish(ctx, result, records)
            verify_records(record_dir, selected, label=label)
        ctx.policy.verify(ctx.configuration_sha256)
        result["status"] = int(bool(findings))
        result["state"] = "findings" if result["status"] else "clean" if selected else "empty scope"
    except (ctx.process.Interrupted, KeyboardInterrupt):
        cancelled.set()
        result.update(state="interrupted", status=130)
        failures.append(f"{label} was interrupted. Analysis is incomplete.")
        raise
    except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.SubprocessError) as error:
        result.update(state="incomplete", status=2)
        failures.append(str(error))
    finally:
        # Keep a single ordered command ledger. Public findings own the classified diagnostics.
        ctx.reports.report_summary(summary(ctx, result, records))
        results = []
        for record in records:
            saved = {k: v for k, v in record.items() if k != "findings"}
            for field in ("log", "export", "plist"):
                if field in saved:
                    path = Path(saved[field])
                    if path.is_file() and path.stat().st_size >= 4096:
                        compress(path)
                        saved[field] += ".zst"
            results.append(saved)
        result["results"] = results
        write_record(manifest, result)
        if result["status"] in (0, 1):
            for receipt in record_dir.glob("*.json"):
                receipt.unlink()
    finished = [row for row in records if row["state"] == "complete" and row["status"] == 0]
    coverage = Coverage("translation_unit", 0, 0)
    if ctx.sources.compilations:
        key = result["database_scope"]
        coverage = ctx.sources.finish_commands((None, key, row["command_index"]) for row in finished)
    return AnalysisResult.assessed(tool, result["status"], findings=findings, coverage=coverage,
                                   failures=failures, skipped=result["state"] == "empty scope")
