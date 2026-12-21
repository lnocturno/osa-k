"""Checkpatch registration."""

from osa_k.analyzers.spec import AnalyzerSpec, PolicySpec
from osa_k.kernel_scripts import checkpatch_script


def run(ctx, selection):
    from .driver import Checkpatch

    return Checkpatch(ctx).analyze(selection)


def policy_spec():
    from . import policy
    from .sources import inventory

    return PolicySpec(policy.SCHEMA, policy.validate, inventory=inventory,
                      native_config=policy.checkpatch_config,
                      defaults={"strict": True, "max_line_length": 100,
                                "version_comparisons": [{
                                    "codes": [{"name": "LINUX_VERSION_CODE", "constructor": "KERNEL_VERSION",
                                               "arity": 3}],
                                    "integers": [], "reason": "Keep the kernel version on the left of comparisons.",
                                }], "logging_calls": [],
                                "disabled_checks": [], "macro_body_layouts": [], "line_layouts": []})


SPEC = AnalyzerSpec(
    "checkpatch", run, "source", binary="checkpatch.pl", override="CHECKPATCH_PATH", locate=checkpatch_script,
    max_jobs=1, executables=("perl",), extra_probes=("perl", "git"),
    selectors=("full", "file", "stdin", "base", "commits"), coverage_units=("file", "patch"),
    policy=policy_spec,
)
