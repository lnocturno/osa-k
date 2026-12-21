"""Coordinate Cppcheck profiles and shared build exports."""

import contextlib
import os
import subprocess
import sys
from osa_k.compilation.request import acquire

from . import call_context
from .adaptation import plan
from .diagnostics import declaration
from .exceptions import inventory, validate_ids
from .inputs import batches, build_profiles, select_profiles
from .profile import ProfilePlan, run_profile
from .assessment import assess_run
from .report import report


def validate_inventory(ctx, log, result, pending):
    sources = {path for profile in pending for path in profile.project_inputs(ctx.root)}
    entries = inventory(ctx.policy, sources=sources)
    ctx.sources.inline_exceptions = entries
    result["inline_exceptions"] = entries
    if result["inline_exceptions"]:
        catalog = ctx.process.run(
            [ctx.executable, "--errorlist"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        log.with_name("cppcheck.diagnostic-ids.xml").write_bytes(catalog.stdout)
        log.with_name("cppcheck.diagnostic-ids.stderr.log").write_bytes(catalog.stderr)
        try:
            if catalog.returncode or catalog.stderr:
                raise ValueError(
                    "Cppcheck diagnostic catalogue failed: "
                    + os.fsdecode(catalog.stderr).strip()
                )
            validate_ids(result["inline_exceptions"], catalog.stdout)
        except ValueError:
            with log.open("ab") as output:
                output.write(b"Cppcheck diagnostic catalogue output:\n")
                output.write(catalog.stdout + catalog.stderr)
            raise


def resolve_absent(ctx, absent):
    # A missing explicit source is only justified by a verified action in another target.
    owners = {item["target"] for item in ctx.sources.compilations if item["verified"] and item["selected"]}
    for row, scope in absent:
        if owners - {scope}:
            row.update(state="skipped", status=0, reason=f"input is inactive in {scope}")
        else:
            row["failures"] = [f"No verified command in another target for {row['target']}"]


def plan_profiles(ctx, selections, databases, result, infer_profile):
    for index, item in enumerate(ctx.rules["advisories"]):
        ctx.findings.declare(f"advisories/{index}", declaration(ctx, item))
    policies = {row["name"]: row for row in ctx.rules["profiles"]}
    pending = []
    absent = []
    for item in selections:
        name, target = item.name, item.target
        settings = policies[name]
        row = dict(profile=name, target=str(target) if target else None,
                   state="failed", mode="not started", status=2, failures=[])
        result["profiles"].append(row)
        try:
            if item.skipped:
                row.update(state="skipped", status=0, reason=item.skipped)
                continue
            if name not in databases:
                row["failures"] = ["Incomplete compiler context"]
                continue
            db = databases[name]
            build = ctx.settings["profiles"][name]
            scope = build["target"]
            groups, missing, excluded = batches(ctx, settings, target, db.commands, item.sources,
                                                verified=db.verified, database=db.scope,
                                                infer_profile=infer_profile)
            if not groups:
                absent.append((row, scope))
                continue
            row.update(excluded_sources=[str(cmd.source) for cmd in excluded],
                       excluded_indices=[cmd.index for cmd in excluded])
            planned = []
            for index, group in enumerate(groups, 1):
                if index > 1:
                    row = dict(profile=name, target=row["target"], mode="configured",
                               status=2, state="failed", failures=[])
                    result["profiles"].append(row)
                row.update(batch=index, batch_count=len(groups), not_in_project=missing,
                           build_target=scope, database=str(db.path), database_scope=db.scope,
                           selected_sources=[str(cmd.source) for cmd in group],
                           command_indices=[cmd.index for cmd in group])
                inputs = plan(group, module=build["kind"] == "kernel")
                planned.append((row, inputs))
            include = build.get("forced_include")
            header = (ctx.root / include["path"]
                      if include and (ctx.root / include["when_exists"]).is_file() else None)
            pending.append(ProfilePlan(name, settings["roots"], settings["call_context"], target, header, planned))
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            row.update(state="failed", status=2, failures=[str(error)])

    resolve_absent(ctx, absent)
    return pending


def run_profiles(ctx, selections, databases, log, checkers, result, *, infer_profile):
    pending = plan_profiles(ctx, selections, databases, result, infer_profile)
    # Validate the union of actual inputs before starting any native batch.
    try:
        validate_inventory(ctx, log, result, pending)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        result["failures"].append(f"Invalid inline exception inventory: {error}")
        return
    for profile in pending:
        run_profile(ctx, profile, log, checkers)
        call_context.analyze(ctx, profile, databases[profile.name], result)


def publish(ctx, data):
    result, totals, outcome = assess_run(data, ctx.sources)
    report(ctx, result, totals)
    return outcome


def dispatch(ctx, arguments):
    log = ctx.reports.log_path("cppcheck.log")
    checkers = ctx.reports.log_path("cppcheck_checkers.log")
    target, selections = select_profiles(ctx.policy, arguments)
    if not selections:
        ctx.sources.inline_exceptions = inventory(ctx.policy)
        print(f"Skipping input outside source scope: {target}", file=sys.stderr)
        return publish(ctx, dict(profiles=[], failures=[], status=0, outcome="no selected inputs"))
    profiles = build_profiles(ctx.settings, selections)
    ctx.compilation.verify(profiles)
    result = {"profiles": [], "failures": [], "status": 2, "outcome": "incomplete"}
    try:
        with ctx.measure("compilation"):
            databases = acquire(ctx, result)
        infer_profile = len(profiles) > 1 and not arguments.profile
        run_profiles(ctx, selections, databases, log, checkers, result,
                     infer_profile=infer_profile)
        result["status"] = max(
            [2 if result["failures"] else 0, *(row["status"] for row in result["profiles"])]
        )
        result["outcome"] = (
            "incomplete"
            if result["status"] == 2
            else "findings"
            if result["status"]
            else "passed with advisories"
            if any(row.get("advisories") for row in result["profiles"])
            else "clean"
        )
    except BaseException:
        # Keep the partial native records, including on cancellation.
        publish(ctx, result)
        raise
    return publish(ctx, result)


def execute(ctx, arguments):
    with contextlib.chdir(ctx.root):
        return dispatch(ctx, arguments)
