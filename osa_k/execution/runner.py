"""Run an analyzer with one console report and a separate evidence directory."""

from dataclasses import asdict, replace
import os
import re
import subprocess
import sys

from osa_k import SCHEMA_VERSION
from osa_k.compilation.export import shared_export as export_database
from osa_k.compilation.manifest import read_manifest
from osa_k.runtime.timing import measure
from osa_k.runtime.jobs import build_environment, resolve_jobs
from osa_k.integration import requirements
from osa_k.execution.plan import RunPlan
from osa_k.runtime.process import Interrupted, run
from osa_k.policy import resolution as policies
from osa_k.registry import ANALYZERS
from osa_k.reporting.evidence import ReportSession, report_inventory
from osa_k.reporting.invocation import Invocation
from osa_k.reporting.metadata import configuration, metadata, print_metadata
from osa_k.reporting.policy import save_policy
from osa_k.runtime.files import write_record
from osa_k.reporting.result import AnalysisResult

from .worker import command as worker_command
from .worker import write_driver


def print_phase(tool, phase):
    print(f"\n{'=' * 72}\n{phase} | {tool}\n{'=' * 72}\n", flush=True)


def resolve_base(root, reference):
    """Pin one unambiguous commit before dispatching a patch worker."""
    command = ["git", "-C", str(root), "-c", "core.warnAmbiguousRefs=true",
               "rev-parse", "--verify", "--end-of-options", reference + "^{commit}"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=15)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"Timed out resolving comparison base {reference!r}") from error
    commit = result.stdout.strip()
    if result.returncode or result.stderr.strip() or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
        raise ValueError(f"Cannot resolve comparison base {reference!r} to one commit. "
                         f"Use a full ref or commit ID. {result.stderr.strip()}")
    return commit


def execute(root, project, check, *, invocation, jobs, shared=None, build=None,
            require_coverage=False, audit=False):
    tool = check.tool
    session = ReportSession.create(invocation.report(tool))
    destination = session.directory
    execution = session.execution
    environment = project.ops.environment or build_environment(jobs)
    request = destination / "request.json"
    command = worker_command("_driver", request)
    data: dict = {**invocation.identity, "schema_version": SCHEMA_VERSION, "analyzer": tool, "command": command,
            "outcome": None, "status": None}
    manifest = destination / "run.json"
    write_record(manifest, data)
    print_phase(tool, "Start")
    result = AnalysisResult.incomplete(tool, "Coordinator did not complete")
    resolve_sources = None
    try:
        data["project_executables"] = requirements.executables(project, check, environment)
        with measure(invocation.timing, tool + "_metadata"):
            details = metadata(root, project, tool, command, environment, build)
        data.update(details)
        native = details["tool"]
        write_record(manifest, data)
        spec = ANALYZERS[tool]
        # Kbuild selects applicable inputs before requiring a checker.
        if not spec.checker and native["binary"] is None:
            raise ValueError(native["version"]["output"])
        if check_version := spec.check_version:
            version = native["version"]
            if version["status"] != 0:
                raise ValueError(f"{tool} version probe failed: {version['output']}")
            check_version(version["output"])
        policy = policies.describe_resolved(check.resolved, check.hashes)
        compilation = check.inputs(*shared) if shared else check.inputs()
        if check.selection.base:
            check = replace(check, selection=replace(check.selection, base=resolve_base(root, check.selection.base)))
        data.update(selection=check.selection.record(), configuration=configuration(project, tool, environment))
        if compilation.targets:
            data["compilation"] = asdict(compilation)
            if compilation.manifest:
                export = read_manifest(invocation.directory / "compilation/export.json", project.spec.name)
                data["project_info"]["required_sources"] = export["producer"]["required_sources"]
        write_driver(request, project, check, jobs, compilation, native["binary"])
        write_record(manifest, data)
        save_policy(destination, policy)
        print_metadata(project, data, policy)
        print_phase(tool, "Run")
        print("Analysis in progress; full output is retained in execution.log.\n", flush=True)
        with execution.open("wb") as output:
            # The driver needs to finish its own two-second native-process
            # escalation and publish evidence before we escalate against it.
            status = run(command, env=environment, stdout=output, stderr=subprocess.STDOUT,
                         progress=f"{tool}: analysis",
                         cancel_timeout=10).returncode
        result = session.receive(tool, status)
        if spec.family == "kbuild" and project.ops.required_sources:
            resolve_sources = project.ops.resolved_sources
    except (Interrupted, KeyboardInterrupt) as error:
        status = 128 + error.signum if isinstance(error, Interrupted) else 130
        result = AnalysisResult.interrupted(tool, status)
        raise
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        result = AnalysisResult.incomplete(tool, str(error))
    finally:
        print_phase(tool, "Result")
        with measure(invocation.timing, tool + "_report"):
            result = session.finish(data, result, require_coverage=require_coverage, audit=audit,
                                    resolve_sources=resolve_sources)
            print_phase(tool, "Reports")
            report_inventory(destination)
    return result.status


def incomplete(root, project, name, error, invocation):
    """Use the same terminal contract even if the driver could not start."""
    try:
        session = ReportSession.create(invocation.report(name))
        command = [sys.executable, "-m", "osa_k", "run", name]
        data = {**invocation.identity, "command": command}
        try:
            data.update(metadata(root, project, name, command, os.environ))
        except (OSError, ValueError, subprocess.CalledProcessError) as failure:
            error = f"{error}. Metadata unavailable: {failure}"
        print_phase(name, "Result")
        session.finish(data, AnalysisResult.incomplete(name, str(error)))
        print_phase(name, "Reports")
        report_inventory(session.directory)
    except (OSError, ValueError, subprocess.CalledProcessError) as failure:
        print(f"{name}: could not retain check record: {failure}", file=sys.stderr)


def prepare_build(project):
    if "build_context" not in project.ops.commands:
        return {}, {}, {}
    result = project.ops.build_context()
    env = result["environment"]
    reserved = policies.scope_variables(project.rules) | {"V"}
    reserved.update(spec.override for spec in ANALYZERS.values() if spec.override)
    if changed := sorted(k for k in reserved & env.keys() if os.environ.get(k) != env[k]):
        raise ValueError(f"build_context cannot change analysis settings: {changed}")
    return result["metadata"], env, result.get("required_sources", {})


def with_environment(project, jobs, overrides=None, *, verbose=False):
    environment = build_environment(jobs, overrides, verbose=verbose)
    return replace(project, ops=replace(project.ops, environment=environment))


def build_context(project, jobs, *, verbose=False):
    metadata, overrides, required = prepare_build(project)
    project = with_environment(project, jobs, overrides, verbose=verbose)
    return metadata, replace(project, ops=replace(project.ops, metadata=metadata, required_sources=required))


def run_checks(project, tools, inputs, *, database=None, manifest=None, jobs=None, verbose=False,
               requested=None, run_dir=None, require_coverage=False, audit=False):
    timing = {}
    with measure(timing, "planning"):
        plan = RunPlan.prepare(project, tools, inputs, database, manifest)
    invocation = Invocation.create(project, tools, requested=requested, directory=run_dir,
                                   compilation=plan.records_compilation)
    invocation.timing.update(timing)
    return run_invocation(invocation, project, plan, jobs=jobs, verbose=verbose,
                          require_coverage=require_coverage, audit=audit)


def run_invocation(invocation, project, plan, *, jobs=None, verbose=False, require_coverage=False, audit=False):
    """Retain partial evidence on cancellation and publish the index last."""
    try:
        jobs = resolve_jobs(jobs)
        project = with_environment(project, jobs, verbose=verbose)
        status = run_plan(invocation, project, plan, jobs, verbose, require_coverage, audit)
    except (Interrupted, KeyboardInterrupt) as error:
        status = 128 + error.signum if isinstance(error, Interrupted) else 130
    return invocation.publish(status)


def prepare_inputs(invocation, project, plan, jobs, verbose):
    builds = plan.builds
    blocked = {}
    build, build_project = {}, project
    if builds:
        try:
            with measure(invocation.timing, "build_context"):
                build, build_project = build_context(project, jobs, verbose=verbose)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            print(f"Project build context: {error}", file=sys.stderr)
            blocked.update(dict.fromkeys(builds, str(error)))
    consumers = plan.consumers
    shared_export = None
    if consumers and not blocked:
        try:
            with measure(invocation.timing, "compile_commands"):
                shared_export = export_database(invocation.directory / "compilation", build_project,
                                                consumers, plan.export_scope)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            print(f"Shared compilation database: {error}", file=sys.stderr)
            blocked.update(dict.fromkeys(consumers, str(error)))
    supplied = [check for check in plan.checks if check.compilation.origin == "supplied"]
    if supplied and (manifest := supplied[0].compilation.manifest):
        try:
            export = read_manifest(manifest, project.spec.name)
            folder = invocation.directory / "compilation"
            folder.mkdir()
            write_record(folder / "export.json", export)
        except (OSError, ValueError) as error:
            blocked.update({check.tool: str(error) for check in supplied})
    return build, build_project, shared_export, blocked


def run_plan(invocation, project, plan, jobs, verbose, require_coverage, audit):
    root = project.paths.root
    for name, error in plan.errors.items():
        incomplete(root, project, name, error, invocation)
    failed = 2 if plan.errors else 0
    build, build_project, shared_export, blocked = prepare_inputs(invocation, project, plan, jobs, verbose)
    if blocked:
        failed = 2
    builds, consumers = plan.builds, plan.consumers
    for check in plan.checks:
        tool = check.tool
        if tool in blocked:
            incomplete(root, project, tool, "Project build failure: " + blocked[tool], invocation)
            continue
        try:
            selected = build_project if tool in builds else project
            status = execute(root, selected, check, jobs=jobs, build=build if tool in builds else {},
                             invocation=invocation, require_coverage=require_coverage, audit=audit,
                             shared=shared_export if tool in consumers else None)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            print(f"{tool}: {error}", file=sys.stderr)
            status = 2
        if status in {130, 143}:
            return status
        failed = max(failed, status)
    return failed
