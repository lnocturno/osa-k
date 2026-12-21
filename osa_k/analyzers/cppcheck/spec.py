"""Register the cppcheck analyzer."""

import re

from osa_k.analyzers.spec import AnalyzerSpec, PolicySpec


def check_version(output):
    # Require a diagnostic catalog that includes uninitvar.
    match = re.match(r"Cppcheck ([0-9]+)\.([0-9]+)(?:\.[0-9]+)?(?:\s|$)", output)
    if not match or tuple(map(int, match.groups())) < (2, 22):
        raise ValueError(f"Cppcheck 2.22 or newer required, got {output or 'empty version output'}")


def run(ctx, selection):
    from .driver import execute

    return execute(ctx, selection)


def profiles(project, resolved, arguments):
    from .inputs import build_profiles, select_profiles

    _, selected = select_profiles(resolved, arguments)
    return build_profiles(resolved.settings, selected)


def probe(ctx, selection):
    from contextlib import ExitStack

    from osa_k.runtime.process import required_tool
    from osa_k.compilation.request import acquire
    from osa_k.compilation.headers import probe_command
    from . import call_context, gcc_graph, inputs
    from .system_headers import batch_headers

    if not ctx.compilation.database:
        return {}
    result = {"failures": []}
    databases = acquire(ctx, result)
    if result["failures"]:
        raise ValueError(", ".join(result["failures"]))
    _, profiles = inputs.select_profiles(ctx.policy, selection)
    policies = {row["name"]: row for row in ctx.rules["profiles"]}
    compilers = set()
    for profile in profiles:
        if profile.skipped:
            continue
        db = databases[profile.name]
        groups, _, _ = inputs.batches(ctx, policies[profile.name], None, db.commands, profile.sources,
                                      verified=db.verified, database=db.scope, infer_profile=False)
        names = policies[profile.name]["call_context"]
        if names and inputs.checks_unused(ctx.rules, profile.target):
            for entry in call_context.select(ctx, profile.name, names, db, {}):
                entry.validate()
                compilers.add(required_tool(gcc_graph.arguments(entry)[0], directory=entry.directory))
        for group in groups:
            for entry in group:
                name = probe_command(entry)[0]
                compilers.add(required_tool(name, directory=entry.directory))
            with ExitStack() as stack:
                batch_headers(ctx, profile.name, policies[profile.name]["roots"], group, stack)
    return {"compilers": sorted(compilers)}


def policy_spec():
    from . import policy, settings
    from .exceptions import inventory

    return PolicySpec(policy.SCHEMA, policy.validate, models=True, configure=settings.configure,
                      defaults=settings.POLICY_DEFAULTS,
                      describe=settings.describe, inventory=inventory)


SPEC = AnalyzerSpec(
    "cppcheck", run, "compilation", profiles=profiles, probe=probe,
    check_version=check_version, resources=("compilers",),
    selectors=("full", "file", "profile"),
    policy=policy_spec,
)
