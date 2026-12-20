"""Register the clang-tidy analyzer."""

from osa_k.analyzers.clang_common.compilation import probe as probe_inputs, profiles
from osa_k.analyzers.spec import AnalyzerSpec, PolicySpec
from . import policy, settings
from .exceptions import inventory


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


SPEC = AnalyzerSpec(
    "clang-tidy", run, "compilation", override="CLANG_TIDY", profiles=profiles, python=("yaml.CSafeLoader",), probe=probe,
    selectors=("full", "scope"), includes="clang_includes",
    policy=PolicySpec(policy.SCHEMA, policy.validate, configure=settings.configure,
                      describe=settings.describe, inventory=inventory,
                      defaults={"check_options": [], "macro_exceptions": [], "compiler_warnings": [],
                                "anchors": [], "external_diagnostics": [], "api_options": {}}),
)
