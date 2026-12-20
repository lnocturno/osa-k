"""Run spatch workers and verify their output and effective options."""

from dataclasses import dataclass
from math import ceil
import os
import selectors
import shlex
import time
import subprocess
import sys
from pathlib import Path

from osa_k.runtime.files import write_record
from .coverage import coverage


def require_pidfd():
    """Check that the host allows monitoring worker exits before launching any."""
    try:
        os.close(os.pidfd_open(os.getpid()))
    except (AttributeError, OSError) as error:
        raise ValueError(f"Coccinelle workers require Linux pidfd_open: {error}") from error


def effective_options(ctx, command, directory):
    result = ctx.process.run(
        [*command, "--print-options-only"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    (directory / "options.log").write_bytes(result.stdout)
    lines = result.stdout.decode(errors="replace").splitlines()
    options = [
        shlex.split(line.removeprefix("options: "))
        for line in lines
        if line.startswith("options: ")
    ]
    if result.returncode or len(options) != 1:
        raise ValueError(f"Cannot verify effective Coccinelle options: {directory / 'options.log'}")
    effective = options[0][1:]
    expected = [*command[1:], "--print-options-only"]
    if effective != expected:
        raise ValueError(
            "Implicit Coccinelle configuration changes the invocation; move its "
            f"options to SPflags for validation: {directory / 'options.log'}"
        )
    return effective


@dataclass
class Job:
    command: list
    group: Path
    output: Path
    started: float = 0
    finished: float = 0
    status: int | None = None

    @property
    def seconds(self):
        return round(self.finished - self.started, 6)


def launch(ctx, jobs, indicator):
    """Wait only on our children. Progress updates never gate slot reuse."""
    deadline = time.monotonic() + indicator.interval
    pending = {}
    with selectors.DefaultSelector() as selector:
        try:
            for job in jobs:
                while len(pending) >= ctx.jobs:
                    deadline = reap(selector, pending, indicator, deadline)
                with job.output.open("wb") as stream:
                    job.started = time.monotonic()
                    child = ctx.process.start([*job.command, "--file-groups", str(job.group)],
                                              stdout=stream, stderr=subprocess.STDOUT)
                    pending[child] = None
                descriptor = os.pidfd_open(child.pid)
                pending[child] = descriptor
                selector.register(descriptor, selectors.EVENT_READ, (child, job))
            while pending:
                deadline = reap(selector, pending, indicator, deadline)
        except BaseException:
            try:
                ctx.process.stop(*pending)
            finally:
                for descriptor in pending.values():
                    if descriptor is not None:
                        os.close(descriptor)
                indicator.clear()
            raise


def reap(selector, pending, indicator, deadline):
    for key, _ in selector.select(max(0, deadline - time.monotonic())):
        child, job = key.data
        job.status = child.wait()
        job.finished = time.monotonic()
        selector.unregister(key.fd)
        os.close(pending.pop(child))
    if time.monotonic() >= deadline:
        indicator.update()
        deadline = time.monotonic() + indicator.interval
    return deadline


def retain_streams(ctx, outputs, log):
    """Preserve native streams, including partial output on interruption."""
    with log.open("ab") as stream:
        for output in outputs:
            if output.exists():
                ctx.reports.copy_output(output, stream)
                if output.stat().st_size:
                    with output.open("rb") as source:
                        source.seek(-1, os.SEEK_END)
                        if source.read(1) != b"\n":
                            stream.write(b"\n")


def prepare_jobs(ctx, command, groups, directory):
    directory.mkdir()
    effective = effective_options(ctx, command, directory)
    write_record(directory / "invocation.json", dict(
        command=command, effective_options=effective, groups=list(map(str, groups)), cwd=str(Path.cwd())
    ))
    return [Job(command, group, directory / f"worker-{index:03d}.log")
            for index, group in enumerate(groups)]


def run_jobs(ctx, batches, log):
    """Each spatch has a private log and parser. Publish in rule and input order."""
    jobs = [job for batch in batches for job in batch]
    indicator = ctx.process.Progress("Coccinelle")
    try:
        with ctx.measure("workers"):
            launch(ctx, jobs, indicator)
    finally:
        retain_streams(ctx, (job.output for job in jobs), log)
    indicator.finish(next((ctx.process.exit_status(job.status) for job in jobs if job.status), 0))
    ctx.timing["workers"].update(jobs=ctx.jobs, tasks=len(jobs),
                                 slot_seconds=round(sum(job.seconds for job in jobs), 6))


def assess_rule(ctx, rule, jobs):
    elapsed = max(job.finished for job in jobs) - jobs[0].started
    ctx.timing.setdefault("rules", []).append(dict(
        rule=rule, group_seconds=[job.seconds for job in jobs], wall_seconds=round(elapsed, 6)
    ))
    status = next((ctx.process.exit_status(job.status) for job in jobs if job.status), 0)
    receipts = []
    for job in jobs:
        if job.status is None:
            raise ValueError(f"Missing Coccinelle worker status for {job.output}")
        receipt = coverage(ctx, job.output, job.group, ctx.process.exit_status(job.status), rule)
        receipts.append(receipt)
        failures = receipt["failures"]
        if failures:
            print(f"Coccinelle analysis is incomplete: {job.output}", file=sys.stderr)
            for failure in failures:
                print(f"  {failure}", file=sys.stderr)
            status = status or 2
    write_record(jobs[0].output.parent / "groups.json.zst", receipts)
    if status:
        print(f"Coccinelle rule {rule} failed (exit status {status}).", file=sys.stderr)
    return status


# Bound the parser history and amortize spatch startup over small batches.
FILES_PER_GROUP = 32


def input_groups(directory, files, definitions=()):
    """Parse each iterator definition file before any consumer in a fresh spatch.

    spatch learns iterator names at call sites. A later definition in the same
    process can then produce a parse error attributed to the generated builtins.
    Keep every input and all native diagnostics, independent of the job limit.
    """
    first = [name for name in files if name in definitions]
    ordered = first + [name for name in files if name not in definitions]
    # Keep two independent queues even for small multi-file checks. The job
    # limit affects scheduling only. Changing parser neighbors changes results.
    count = min(len(files), max(2, len(first), ceil(len(files) / FILES_PER_GROUP)))
    groups = []
    for index in range(count):
        group = directory / f"inputs-{index:03d}.txt"
        group.write_bytes(b"".join(os.fsencode(name) + b"\n\n" for name in ordered[index::count]))
        groups.append(group)
    return groups
