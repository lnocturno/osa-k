"""Run Sparse or Smatch through the selected module Kbuild."""

from collections import Counter
import contextlib
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from osa_k.execution.worker import checker_command
from osa_k.reporting.reports import build_diagnostics
from osa_k.runtime.files import write_record
from osa_k.reporting.result import AnalysisResult

from .coverage import coverage, select_sources, summarize
from .diagnostics import collect_logs, select_findings
from .records import DIAGNOSTIC, diagnostic_kind, read_records
from .report import report
from .settings import OPTIONS
from .smatch_model import prepare


def kernel_tree():
    kernel = Path(os.environ.get("KERNEL_BUILD", ""))
    if not kernel.is_absolute():
        raise ValueError("Expected an absolute KERNEL_BUILD path for the module build")
    if not kernel.is_dir():
        raise ValueError(f"KERNEL_BUILD directory is unavailable: {kernel}")
    return kernel


def validate_checker(ctx, checker, log, directory, tool):
    """Honor the selected kernel's capability probe before compiling the module."""
    kernel = kernel_tree()
    for name in ("include/config/kernel.release", "include/config/auto.conf", "scripts/checker-valid.sh"):
        if (kernel / name).is_file():
            ctx.sources.remember(f"kernel/{name}", (kernel / name).read_bytes())
    probe = kernel / "scripts/checker-valid.sh"
    try:
        probe.lstat()
    except FileNotFoundError:
        # Older supported kernels do not have this additional capability gate.
        return
    probes = directory / "probe"
    probes.mkdir()
    command = [str(probe), *checker_command(ctx, probes, probe=True), *checker,
               *shlex.split(os.environ.get("CHECKFLAGS", ""))]
    result = ctx.process.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=ctx.root
    )
    records, failures = read_records(probes, tool, ctx.binary)
    frontend = any(
        diagnostic_kind(DIAGNOSTIC.match(line), tool) == "frontend"
        for row in records
        if row["log"].is_file()
        for line in row["log"].read_text(errors="replace").splitlines()
    )
    accepted = (
        result.returncode == 0
        and result.stdout.strip() == b"1"
        and bool(records)
        and not failures
        and not frontend
    )
    with log.open("ab") as output:
        output.write(f"Kbuild checker validation: {probe}\n".encode())
        for row in records:
            if row["log"].is_file():
                output.write(row["log"].read_bytes())
        for failure in failures:
            output.write((failure + "\n").encode())
        if not accepted:
            output.write(result.stdout)
            output.write(f"\nChecker rejected (probe exit status {result.returncode}).\n".encode())
    if not accepted:
        raise ValueError("Kbuild checker probe rejected; install a compatible analyzer. "
                         "Module build was not started.")


def publish_result(ctx, tool, result, coverage=None):
    failures = [*result.get("failures", []), *result.get("frontend_errors", [])]
    if status := result.get("make_status"):
        failures.append(f"Kbuild failed with exit {status}")
    assessment = AnalysisResult.assessed(tool, result["exit_status"], findings=result.get("findings", 0),
                                   failures=failures, coverage=coverage, skipped=result["state"] == "skipped")
    report(ctx, tool, result)
    return assessment


def checker_steps(ctx, directory, checker):
    steps = []
    for index, module in enumerate(ctx.modules):
        if not module.is_dir() or module.resolve() != module:
            raise ValueError(f"Invalid Kbuild directory: {module}")
        folder = directory / f"step-{index}"
        folder.mkdir()
        steps.append((module, [*checker_command(ctx, folder), *checker], folder / "build.log"))
    return steps


def record_calls(ctx, records):
    steps_by_module = {step["module"]: step for step in ctx.sources.kbuild}
    for row in records:
        if not row["skipped"]:
            step = steps_by_module[row["module"]]
            step["calls"].append(dict(file=Path(row["file"]).relative_to(ctx.root).as_posix(),
                                      directory=row["directory"], completed=row["state"] == "complete"
                                      and row["returncode"] == 0 and not row.get("frontend_failed")))


def analyze(ctx, tool, files, model, *, explicit):
    log = ctx.reports.log_path(tool + ".log")
    build = ctx.reports.log_path(tool + ".build.log")
    summary = log.with_suffix(".json")
    directory = Path(tempfile.mkdtemp(prefix=tool + "-checks-", dir=log.parent))
    result = {
        "state": "started",
        "records": str(directory),
        "selected_files": files,
        "configuration": {key: os.environ.get(key) for key in ctx.project.spec.build_variables},
    }
    write_record(summary, result)
    checker = []
    if tool == "smatch":
        checker.extend(OPTIONS)
        checker.append("--data=" + str(model))
    print(
        f"{tool.capitalize()}: module analysis; {len(files)} files selected",
        file=sys.stderr,
        flush=True,
    )
    ctx.reports.show_log(build, "Kbuild log")
    ctx.reports.show_log(directory, "Checker records")
    try:
        validate_checker(ctx, checker, build, directory, tool)
        steps = checker_steps(ctx, directory, checker)
        with ctx.measure("kbuild_check"):
            statuses = ctx.project.ops.kbuild_check(steps)
    except (OSError, ValueError) as error:
        result.update(state="incomplete", failures=[str(error)], exit_status=2,
                      build_messages=build_diagnostics(build, failed=True))
        return publish_result(ctx, tool, result)
    status = next((code for code in statuses if code), 0)
    records, failures = [], []
    probes, probe_failures = read_records(directory / "probe", tool, ctx.binary)
    failures.extend(probe_failures)
    step_results = []
    announced = Counter()
    with build.open("ab") as stream:
        for (module, _, step_log), code in zip(steps, statuses, strict=True):
            with step_log.open("rb") as source:
                shutil.copyfileobj(source, stream)
            rows, errors = read_records(step_log.parent, tool, ctx.binary)
            extra, invalid = read_records(step_log.parent / "probe", tool, ctx.binary)
            expected, missing = coverage(ctx, module, step_log, rows)
            label = module.relative_to(ctx.root).as_posix()
            for row in rows:
                row["module"] = label
            step_results.append(dict(module=label, status=code, checks=expected.total()))
            ctx.sources.kbuild.append(dict(module=label, announced=sorted(ctx.sources.names(expected.elements())),
                                            calls=[]))
            records.extend(rows)
            probes.extend(extra)
            announced.update(expected)
            failures.extend(f"{label}: {error}" for error in [*errors, *invalid, *missing])
    try:
        ctx.policy.verify(ctx.configuration_sha256)
    except (OSError, ValueError) as error:
        failures.append(str(error))
    # Kbuild may finish in any order. Keep duplicates but omit the random model directory.
    commands = [[row["directory"], *("--data=<models>" if model and arg == f"--data={model}" else arg
                                    for arg in row["arguments"])] for row in records if not row["skipped"]]
    ctx.sources.remember("kbuild/commands", sorted(commands))
    frontend = collect_logs(log, records, probes, tool)
    record_calls(ctx, records)
    messages = build_diagnostics(build, failed=bool(status))
    findings = select_findings(ctx, records, files, tool, explicit=explicit)
    not_built, measured, counts = summarize(
        ctx, files, records, probes, failures, announced, explicit=explicit
    )
    if explicit and not_built:
        failures.append(f"Requested C source was not built: {not_built[0]}")
    if explicit and files[0].endswith(".h"):
        # A diagnostic filter cannot establish that the preprocessor included a header.
        measured = None
    complete = not (status or failures or frontend)
    exit_status = 2 if not complete else int(bool(findings))
    result.update(
        state="complete" if complete else "incomplete",
        make_status=status,
        steps=step_results,
        check_steps=announced.total(),
        requested_file=files[0] if explicit else None,
        checker_records=len(records),
        failures=failures,
        frontend_errors=frontend,
        findings=findings,
        build_messages=messages,
        not_built=not_built,
        exit_status=exit_status,
        coverage=counts,
        build_notices=[
            line
            for line in build.read_text(errors="replace").splitlines()
            if line.startswith("Skipping BTF generation")
        ],
    )
    return publish_result(ctx, tool, result, measured)


def execute(ctx, tool, arguments):
    targets = [arg for arg in arguments if arg]
    if len(targets) > 1:
        raise ValueError("Expected at most one source file")
    target = targets[0] if targets else ""
    files = select_sources(ctx, target)
    if not files:
        return publish_result(ctx, tool, {"state": "skipped", "exit_status": 0})
    if ctx.binary is None:
        return publish_result(
            ctx,
            tool,
            {
                "state": "incomplete",
                "exit_status": 1,
                "failures": [f"{tool} not found. Install it manually."],
            },
        )
    with contextlib.ExitStack() as resources:
        model = None
        if tool == "smatch":
            model = Path(resources.enter_context(tempfile.TemporaryDirectory(prefix="osa-k-smatch.")))
            try:
                prepare(ctx, model)
                for path in model.iterdir():
                    if path.is_file():
                        ctx.sources.remember(f"model/{path.name}", path.read_bytes())
            except RuntimeError as error:
                return publish_result(
                    ctx, tool, {"state": "incomplete", "exit_status": 1, "failures": [str(error)]}
                )
        try:
            return analyze(ctx, tool, files, model, explicit=bool(target))
        finally:
            ctx.reports.show_log(ctx.reports.directory / (tool + ".log"))
