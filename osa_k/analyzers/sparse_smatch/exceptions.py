"""Match reviewed diagnostics against the current checker invocation."""

from itertools import pairwise
from pathlib import Path
import re

from osa_k.analyzers.spec import PolicySpec
from osa_k.policy.schema import validate_paths
from . import settings

KERNEL = {"kernel_exceptions": [{"header": str, "message": str, "reason": str}]}
SOURCE = {"source_exceptions": [{"file": str, "function": str, "message": str, "reason": str}]}


def validate(path, rules, _settings, _project):
    for group, field in (("kernel_exceptions", "header"), ("source_exceptions", "file")):
        entries = rules.get(group, ())
        validate_paths(path, [entry[field] for entry in entries])
        seen = set()
        for entry in entries:
            if field == "header" and not entry[field].endswith(".h"):
                raise ValueError(f"{path}: expected a kernel header")
            if field == "file" and not re.fullmatch(r"[a-zA-Z_]\w*", entry["function"], re.ASCII):
                raise ValueError(f"{path}: invalid function name")
            key = (entry[field], entry.get("function"), entry["message"])
            if key in seen:
                raise ValueError(f"{path}: duplicate {group} entry")
            seen.add(key)


SPARSE = PolicySpec(KERNEL, validate, defaults={"kernel_exceptions": []})
SMATCH = PolicySpec({**KERNEL, **SOURCE}, validate, models=True, describe=settings.describe,
                    defaults={"kernel_exceptions": [], "source_exceptions": []})


def kernel_root(root, row):
    """Only a unique forced include can identify an external kernel tree."""
    args = row["arguments"]
    roots = set()
    for before, value in pairwise(args):
        if before != "-include" or not value.endswith("kconfig.h"):
            continue
        header = (Path(row["directory"]) / value).resolve()
        if header.parts[-3:] == ("include", "linux", "kconfig.h") and header.is_file():
            roots.add(header.parents[2])
    if len(roots) == 1:
        tree = roots.pop()
        if not tree.is_relative_to(root) and not root.is_relative_to(tree):
            return tree
    return None


class Exceptions:
    def __init__(self, ctx):
        self.root = ctx.root
        self.source = {}
        self.kernel = {}
        for group in ("kernel_exceptions", "source_exceptions"):
            for index, entry in enumerate(ctx.rules.get(group, ())):
                key = ctx.findings.declare(f"{group}/{index}", dict(entry, rule=None, scope="policy"))
                if "header" in entry:
                    self.kernel[entry["header"], entry["message"]] = key
                else:
                    self.source[self.root / entry["file"], entry["function"] + "()", entry["message"]] = key

    def matcher(self, row):
        tree = kernel_root(self.root, row) if self.kernel else None

        def match(filename, function, message):
            if tree and filename and filename.is_relative_to(tree):
                return self.kernel.get((filename.relative_to(tree).as_posix(), message))
            return self.source.get((filename, function, message))
        return match
