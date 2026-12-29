"""Register the two Kbuild checkers with their shared execution path."""

from osa_k.analyzers.spec import AnalyzerSpec, PolicySpec
from .checker import check


def run(ctx, selection):
    from .driver import execute

    return execute(ctx, ctx.policy.name, selection.files)


def probe(ctx, selection):
    import os
    from .driver import kernel_tree
    from .smatch_model import installed_data

    if "build_context" in ctx.project.ops.commands:
        return {}
    kernel = kernel_tree()
    checker = kernel / "scripts/checker-valid.sh"
    if os.path.lexists(checker) and not (checker.is_file() and os.access(checker, os.X_OK)):
        raise ValueError(f"Kernel checker probe is not executable: {checker}")
    info = {"KERNEL_BUILD": str(kernel)}
    if ctx.policy.name == "smatch":
        info["smatch_data"] = str(installed_data(ctx.root, ctx.process.analyzer))
    return info


def sparse_policy():
    from .exceptions import KERNEL, validate

    return PolicySpec(KERNEL, validate, defaults={"kernel_exceptions": []})


def smatch_policy():
    from . import settings
    from .exceptions import KERNEL, SOURCE, validate

    return PolicySpec({**KERNEL, **SOURCE}, validate, models=True, describe=settings.describe,
                      defaults={"kernel_exceptions": [], "source_exceptions": []})


SPARSE = AnalyzerSpec("sparse", run, "kbuild", description="Kernel type and address space checks",
                      checker=check, includes="checker_includes", selectors=("full", "file"),
                      probe=probe, resources=("KERNEL_BUILD",), policy=sparse_policy)
SMATCH = AnalyzerSpec("smatch", run, "kbuild", description="Kernel data flow analysis",
                      checker=check, includes="checker_includes", selectors=("full", "file"),
                      probe=probe, resources=("KERNEL_BUILD", "smatch_data"),
                      policy=smatch_policy)
