"""Run kernel Coccinelle rules without changing source files."""

import contextlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from osa_k.reporting.result import AnalysisResult, Coverage
from osa_k.runtime.process import executable_path

from .exceptions import selected_exceptions
from .iterators import definitions
from .model import prepare as prepare_model
from .results import collect, summary
from .rules import instrument_rule, select_rules
from .workers import assess_rule, input_groups, prepare_jobs, require_pidfd, run_jobs


def select_inputs(ctx, arguments):
    if arguments:
        paths = [Path(arguments[0])]
    else:
        paths = ctx.scope.tracked()
    files = []
    for path in paths:
        if not ctx.scope.includes(path):
            continue
        path = path.resolve()
        if not path.is_file():
            raise ValueError(f"Coccinelle input does not exist: {path}")
        name = path.relative_to(ctx.root).as_posix()
        if "\n" in name or "\r" in name:
            raise ValueError(f"Coccinelle cannot represent this input in a file group: {name!r}")
        files.append(name)
    return files


def prepare_rules(ctx, spatch, rules, workers, groups):
    flags = ["--parse-error-msg", "--disable-worth-trying-opt", "--no-show-diff"]
    runs, batches = [], []
    for index, (rule, options) in enumerate(rules, 1):
        adapted = workers / f"{index:03d}-{rule.name}"
        adaptation = instrument_rule(rule, adapted)
        original = shutil.copyfile(rule, workers / f"original-{index:03d}-{rule.name}")
        ctx.sources.remember(f"rule/{rule.stem}", original.read_bytes())
        if ctx.sources.input_sha256[f"rule/{rule.stem}"] != adaptation["source_sha256"]:
            raise ValueError(f"Coccinelle rule changed while preparing it: {rule}")
        ctx.sources.remember(f"options/{rule.stem}", options)
        print(f"  Preparing [{index}/{len(rules)}] {rule.name}", file=sys.stderr, flush=True)
        command = [
            spatch,
            "-D",
            "report",
            *flags,
            "--cocci-file",
            str(adapted),
            *options,
        ]
        builtins = workers / f"{index:03d}-builtins.h"
        command = prepare_model(ctx, spatch, command, builtins)
        ctx.sources.remember(f"builtins/{rule.stem}", builtins.read_bytes())
        directory = workers / f"{index:03d}-report"
        batches.append(prepare_jobs(ctx, command, groups, directory))
        runs.append(dict(rule=rule.stem, source=str(rule), mode="report", groups=len(groups),
                         directory=str(directory), adaptation=adaptation))
    return runs, batches


def run_rules(ctx, spatch, rules, workers, groups, log):
    with ctx.measure("preparation"):
        runs, batches = prepare_rules(ctx, spatch, rules, workers, groups)
    run_jobs(ctx, batches, log)
    with ctx.measure("assessment"):
        for run, jobs in zip(runs, batches, strict=True):
            run["status"] = assess_rule(ctx, run["rule"], jobs)
    return runs


def analyze(ctx, selection, log, spatch):
    arguments = selection.files
    rules, skipped = select_rules(ctx, spatch, selection.rule)
    files = select_inputs(ctx, arguments)
    if arguments:
        ctx.sources.select("requested", files, candidates=[Path(arguments[0]).resolve()])
    else:
        ctx.sources.select("tracked", files, candidates=ctx.scope.candidates)
    entries = selected_exceptions(ctx, files, rules)
    for entry in entries:
        ctx.findings.source(entry)
    if not files:
        ctx.reports.report_summary("Coccinelle: SKIP; no inputs selected after exclusions.\n"
        )
        return AnalysisResult.assessed("coccicheck", 0, skipped=True)
    print(f"Coccinelle: {len(files)} files; {len(rules)} rules", file=sys.stderr, flush=True)
    ctx.reports.show_log(log)
    workers = Path(tempfile.mkdtemp(prefix=log.name + ".workers-", dir=log.parent))
    ctx.reports.show_log(workers, "Worker logs")
    catalog = ctx.settings["files"].get("iterators")
    model_sources = {item["file"] for item in definitions(ctx.root, ctx.root / catalog)} if catalog else set()
    model_sources.update(ctx.settings["model_sources"])
    groups = input_groups(workers, files, model_sources)
    runs = run_rules(ctx, spatch, rules, workers, groups, log)
    failures = [run["status"] for run in runs if run["status"]]
    status = failures[0] if failures else 0
    print(
        f"Finished {len(rules)} Coccinelle rule invocations for {len(files)} selected inputs.",
        file=sys.stderr,
    )
    print(f"{len(skipped)} unsupported rules skipped; {len(failures)} rules failed.", file=sys.stderr)
    with ctx.measure("assessment"):
        result = collect(ctx, runs, entries)
    ctx.sources.coccinelle = dict(skipped_rules=skipped, coverage_limits=result["coverage_limits"],
                                  tool_warnings=result["tool_warnings"])
    for row in result["findings"]:
        column, _, end = (row["column"] or "").partition("-")
        ctx.findings.add(severity="report", rule=row["rule"], line=row["line"],
                         **ctx.findings.location(ctx.root, row["file"]),
                         column=int(column) if column else None, end_column=int(end) if end else None,
                         message=row["message"], matches=[ctx.findings.source(entry) for entry in row["matches"]])
    findings = [row for row in result["findings"] if not row["exception"]]
    if findings:
        print("Coccinelle reported findings; inspect the complete log.", file=sys.stderr)
        status = status or 1
    text = summary(
        ctx, result, files, runs, skipped, entries, status, verbose=os.environ.get("V") == "1"
    )
    (workers / "rules.json").write_text(json.dumps(runs, indent=2) + "\n")
    (workers / "findings.json").write_text(json.dumps(result, indent=2) + "\n")
    ctx.reports.report_summary(text)
    if runs and not failures and not result["incomplete"]:
        ctx.sources.completed = ctx.sources.selected.copy()
    reasons = [f"{row['rule']}: {row['message']}" for row in result["incomplete"]]
    if failures and not reasons:
        reasons = [f"{row['rule']}: exit {row['status']}" for row in runs if row["status"]]
    return AnalysisResult.assessed("coccicheck", status, findings=len(findings),
                                   failures=reasons, skipped=not runs,
                                   coverage=Coverage("rule", len(runs), len(runs) - len(failures), len(skipped)))


def execute(ctx, selection):
    if len(selection.files) > 1:
        raise ValueError("Expected at most one source file")
    log = ctx.reports.log_path("cocci_kernel.log")
    spatch = executable_path(ctx.executable)
    if not spatch:
        print("Coccinelle is not installed: spatch was not found.", file=sys.stderr)
        ctx.reports.report_summary("Coccinelle: spatch was not found.\n")
        return AnalysisResult.incomplete("coccicheck", "spatch was not found", 1)
    require_pidfd()
    with contextlib.chdir(ctx.root):
        return analyze(ctx, selection, log, spatch)
