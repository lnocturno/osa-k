"""Register the csa analyzer."""

from osa_k.analyzers.clang_common.compilation import probe, profiles
from osa_k.analyzers.spec import AnalyzerSpec, PolicySpec
from . import policy, settings
from .exceptions import inventory


def run(ctx, selection):
    from .driver import execute

    return execute(ctx, selection)


SPEC = AnalyzerSpec(
    "csa", run, "compilation", binary="clang", override="CSA_CLANG", profiles=profiles, probe=probe,
    selectors=("full", "scope"), includes="clang_includes",
    policy=PolicySpec(policy.SCHEMA, policy.validate, models=True, defaults={"anchors": [], "external_diagnostics": []},
                      describe=settings.describe, inventory=inventory),
)
