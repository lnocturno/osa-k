"""List the built-in analyzers in their default execution order."""

from osa_k.analyzers.checkpatch.spec import SPEC as CHECKPATCH
from osa_k.analyzers.clang_tidy.spec import SPEC as CLANG_TIDY
from osa_k.analyzers.coccicheck.spec import SPEC as COCCICHECK
from osa_k.analyzers.cppcheck.spec import SPEC as CPPCHECK
from osa_k.analyzers.csa.spec import SPEC as CSA
from osa_k.analyzers.sparse_smatch.spec import SMATCH, SPARSE


def register(*specs):
    registry = {}
    for spec in specs:
        if spec.name in registry or spec.name == "all":
            raise ValueError(f"Duplicate or reserved analyzer name: {spec.name}")
        registry[spec.name] = spec
    return registry


ANALYZERS = register(CHECKPATCH, CSA, CLANG_TIDY, CPPCHECK, COCCICHECK, SPARSE, SMATCH)
