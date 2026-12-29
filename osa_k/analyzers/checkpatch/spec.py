"""Checkpatch registration."""

from osa_k.analyzers.spec import AnalyzerSpec, PolicySpec
from osa_k.kernel_scripts import checkpatch_script
from osa_k.runtime.process import ToolError

JSON_PP_PROBE = ("-MJSON::PP", "-e", "1")


def probe(ctx, selection):
    if ctx.process.available("perl"):
        result = ctx.process.run(["perl", *JSON_PP_PROBE])
        if result.returncode:
            raise ToolError("JSON::PP", "Perl cannot load the JSON encoder", missing=True)
    return {}


def run(ctx, selection):
    from .driver import Checkpatch

    return Checkpatch(ctx).analyze(selection)


def policy_spec():
    from . import policy
    from .sources import inventory

    return PolicySpec(policy.SCHEMA, policy.validate, inventory=inventory,
                      native_config=policy.checkpatch_config,
                      defaults={"version_comparisons": [], "logging_calls": [],
                                "disabled_checks": [], "macro_body_layouts": [], "line_layouts": []})


SPEC = AnalyzerSpec(
    "checkpatch", run, "source", description="Coding style",
    binary="checkpatch-json.pl", locate=checkpatch_script,
    max_jobs=1, executables=("perl", "diff"), extra_probes=("perl", "git"),
    selectors=("full", "file", "stdin", "base", "commits"), coverage_units=("file", "patch"),
    policy=policy_spec, probe=probe,
)
