"""Repeat a Checkpatch selection without executing saved commands or restoring an environment."""

from .selection import Selection
from osa_k.registry import ANALYZERS

from osa_k.policy.resolution import describe_resolved
from osa_k.reporting.audit import environment_gaps, reproducibility
from osa_k.reporting.invocation import Invocation, saved_report
from osa_k.reporting.metadata import metadata
from osa_k.runtime.jobs import resolve_jobs
from osa_k.runtime.timing import measure
from .plan import CheckPlan, RunPlan
from .runner import run_invocation, with_environment


def verify(saved, run, policy):
    original, _, _, settings = saved
    # Compare semantic settings. Checkouts and native scripts can move.
    gaps = environment_gaps(run)
    if gaps:
        raise ValueError("Replay requires complete inputs: " + ", ".join(gaps))
    for key in ("commit", "osa_k"):
        if run[key]["output"] != original[key]["output"]:
            raise ValueError(f"Replay requires {key} revision {original[key]['output']}")
    for key in ("sha256", "data_sha256"):
        if run["tool"][key] != original["tool"][key]:
            raise ValueError(f"Checkpatch {key} differs from the saved report")
    for key in ("perl", "git"):
        if run["environment_tools"][key] != original["environment_tools"][key]:
            raise ValueError(f"Replay requires matching {key} versions")
    for key in ("project", "configured_policy", "scope_environment", "tool_setup",
                "native_files_sha256", "generated_native_config", "effective_excluded_directories"):
        if policy[key] != settings[key]:
            raise ValueError(f"Replay requires the recorded {key}")


def replay(project, directory):
    project.select("checkpatch")
    root = project.paths.root
    jobs = resolve_jobs()
    project = with_environment(project, jobs)
    try:
        saved = saved_report(directory, "checkpatch")
        run, sources, findings, _ = saved
        inputs = Selection.read(run["selection"], ANALYZERS["checkpatch"])
        if inputs.mode not in {"full", "diff", "commits"}:
            raise ValueError("Replay supports full, diff and commits selections")
        if gaps := reproducibility(run, sources)["gaps"]:
            raise ValueError("Incomplete replay evidence: " + ", ".join(gaps))
        timing = {}
        with measure(timing, "planning"):
            plan = CheckPlan.prepare(project, "checkpatch", inputs)
        current = metadata(root, project, plan.tool, [], project.ops.environment)
        verify(saved, current, describe_resolved(plan.resolved, plan.hashes))
    except (AttributeError, IndexError, KeyError, TypeError) as error:
        raise ValueError(f"Invalid replay evidence: {error}") from error

    invocation = Invocation.create(project, (plan.tool,))
    invocation.timing.update(timing)
    status = run_invocation(invocation, project, RunPlan([plan], {}), jobs=jobs)
    if status not in (0, 1):
        return status
    new, inventory, diagnostics, effective = saved_report(invocation.directory, plan.tool)
    verify(saved, new, effective)
    if inventory != sources or diagnostics != findings:
        raise ValueError("Replay differs from the original selection, coverage or diagnostics")
    print("Replay matched the recorded selection, coverage and diagnostics.")
    return status
