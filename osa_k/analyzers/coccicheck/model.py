"""Extend native Coccinelle parser hints without replacing installed models."""

import functools
import re
import subprocess
from pathlib import Path

from .iterators import native_definitions


@functools.cache
def installed_builtins(spatch, run):
    help_text = run([spatch, "--help"], stdout=subprocess.PIPE, check=True).stdout.decode()
    match = re.search(r"^\s*--macro-file-builtins\s+.*\(default=(.+)\)\s*$",
                      help_text, re.MULTILINE)
    if not match:
        raise ValueError("Coccinelle did not identify its default macro builtins")
    return Path(match[1])


def macro_file(ctx, spatch, options):
    source = None
    retained = []
    arguments = iter(options)
    for option in arguments:
        if option == "--macro-file-builtins":
            value = next(arguments, None)
            if not value or value.startswith("-"):
                raise ValueError("Coccinelle --macro-file-builtins requires a file")
            source = Path(value)
        elif option.startswith("--macro-file-builtins="):
            source = Path(option.split("=", 1)[1])
        else:
            retained.append(option)
    if source is None:
        source = installed_builtins(spatch, ctx.process.run)
    return source, retained


def prepare(ctx, spatch, options, destination):
    """Preserve the selected native builtins and append project parser hints."""
    source, retained = macro_file(ctx, spatch, options)
    hints = (ctx.root / ctx.settings["files"].get("macros")).read_bytes() if ctx.settings["files"].get("macros") else b""
    iterators = native_definitions(ctx).encode() if ctx.settings["files"].get("iterators") else b""
    builtins = source.read_bytes() + b"\n" + hints + iterators
    if definitions := ctx.settings["source_definitions"]:
        builtins += ("\n" + "\n".join(definitions) + "\n").encode()
    destination.write_bytes(builtins)
    return [*retained, "--macro-file-builtins", str(destination)]
