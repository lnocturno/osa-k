"""Apply the native input exclusions before invoking a Kbuild checker."""

import os
from pathlib import Path

from .records import capture


def check(ctx, tool, arguments, *, directory, probe):
    if tool not in {"sparse", "smatch"} or not arguments:
        raise ValueError("Expected sparse or smatch and a Kbuild input")
    # Native arguments are relative to the checker's cwd. CHECK announcements
    # can also use module- or repository-relative names.
    source = Path(arguments[-1]).resolve()
    if probe:
        return capture(directory, tool, ctx.binary, arguments, source, echo=True)
    # Kbuild can repeat checker-valid.sh with a suffixless mktemp input.
    # TMPDIR may be inside the module. Never classify a local .c file by name.
    temporary = os.environ.get("TMPDIR") or "/tmp"
    if not source.is_relative_to(ctx.root) or (
        source.suffix != ".c" and source.parent == Path(temporary).resolve()
    ):
        probes = Path(directory) / "probe"
        probes.mkdir(exist_ok=True)
        return capture(probes, tool, ctx.binary, arguments, source, echo=True)
    reason = ctx.scope.input_exclusion(Path(arguments[-1]))
    if not reason:
        flags = []
        for header in ctx.policy.headers(source):
            flags.extend(("-include", str(ctx.root / header["path"])))
        arguments = [*arguments[:-1], *flags, "-fmax-warnings=unlimited", arguments[-1]]
    return capture(directory, tool, ctx.binary, arguments, source, reason=reason)
