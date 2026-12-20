"""Adapt GCC warning switches without changing the configured C/ABI context."""

from pathlib import Path

from osa_k.compilation.command import argument_groups

GCC_WARNINGS = {
    "-Werror=designated-init", "-Wimplicit-fallthrough=5", "-Wno-alloc-size-larger-than",
    "-Wno-analyzer-out-of-bounds", "-Wno-dangling-pointer", "-Wno-maybe-uninitialized",
    "-Wno-stringop-overflow", "-Wvla-larger-than=1",
}


def arguments(entry):
    kept = []
    for group in argument_groups(entry["arguments"], entry["file"]):
        arg = group[0]
        if arg in GCC_WARNINGS or arg == "-Werror":
            reason = ("GCC-only warning option" if arg in GCC_WARNINGS else
                      "Collect warnings separately; frontend errors still fail")
            entry["removed"].append({"arguments": [arg], "reason": reason})
        elif not arg.startswith("-") and (Path(entry["directory"]) / arg).resolve() == Path(
                entry["file"]):
            # The filename is passed to the driver, not repeated after '--'.
            continue
        else:
            kept.extend(group)
    # Preserve every macro expansion note for scoped diagnostic attribution.
    return [*kept, "-fmacro-backtrace-limit=0", "-fno-color-diagnostics"]
