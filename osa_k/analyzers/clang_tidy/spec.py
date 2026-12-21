"""Register the clang-tidy analyzer."""

from osa_k.analyzers.clang_common.spec import probe as probe_inputs, profiles
from osa_k.analyzers.spec import AnalyzerSpec, PolicySpec


def run(ctx, selection):
    from .driver import execute

    return execute(ctx, selection)


def probe(ctx, selection):
    from .driver import load_yaml

    probe_inputs(ctx, selection)
    try:
        version = load_yaml().__version__
    except ValueError as error:
        raise ImportError(str(error), name="yaml.CSafeLoader") from error
    return {"yaml": version}


def policy_spec():
    from . import policy, settings
    from .exceptions import inventory

    return PolicySpec(policy.SCHEMA, policy.validate,
                      describe=settings.describe, inventory=inventory,
                      defaults={"extra_checks": [], "disabled_checks": [], "check_options": [], "macro_exceptions": [], "compiler_warnings": [],
                                "anchors": [], "external_diagnostics": [],
                                "string_compare_functions": [], "checked_functions": []})


SPEC = AnalyzerSpec(
    "clang-tidy", run, "compilation", override="CLANG_TIDY", profiles=profiles, python=("yaml.CSafeLoader",), probe=probe,
    selectors=("full", "scope"), includes="clang_includes",
    policy=policy_spec,
)
