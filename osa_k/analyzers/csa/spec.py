"""Register the csa analyzer."""

from osa_k.analyzers.clang_common.spec import probe, profiles
from osa_k.analyzers.spec import AnalyzerSpec, PolicySpec


def run(ctx, selection):
    from .driver import execute

    return execute(ctx, selection)


def policy_spec():
    from . import policy, settings
    from .exceptions import inventory

    return PolicySpec(policy.SCHEMA, policy.validate, models=True, defaults={"anchors": [], "external_diagnostics": []},
                      describe=settings.describe, inventory=inventory)


SPEC = AnalyzerSpec(
    "csa", run, "compilation", description="Clang Static Analyzer",
    binary="clang", override="CSA_CLANG", profiles=profiles, probe=probe,
    selectors=("full", "scope"), includes="clang_includes",
    policy=policy_spec,
)
