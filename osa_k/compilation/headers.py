"""Resolve includes with the compiler's ordered search lists, without building."""

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import subprocess

from osa_k.runtime.process import ToolError, required_tool
from .command import compiler_output, gcc_parameter

INCLUDE_FLAGS = ("-iquote", "-I", "-isystem", "-idirafter")


def probe_operands(group, includes):
    arg = group[0]
    if arg.startswith("@"):
        raise ValueError("Expand compiler response files before importing the database")
    if compiler_output(arg):
        return ()
    if arg.startswith(INCLUDE_FLAGS):
        return group if includes else ()
    if arg in {"-include", "-x"}:
        return ()
    if gcc_parameter(group) is not None or arg in {"--sysroot", "-isysroot", "-target", "--target", "-B"}:
        return group
    if arg.startswith(("-D", "-U", "-W", "-g")) or arg == "-pipe":
        return ()
    if arg.startswith(("-f", "-m", "-O", "-std=", "--sysroot=", "--target=",
                         "-B")) or arg in {"-ansi", "-pthread", "-undef", "-nostdinc", "-pg",
                                          "-nobuiltininc", "-nostdlibinc"}:
        return (arg,)
    if arg.startswith("-"):
        raise ValueError(f"Unsupported compiler context option: {arg}")
    return ()


def probe_command(entry, *, includes=False):
    """Keep ABI and dialect flags. Never replay output or forced include recipes."""
    args = entry.arguments
    if not args or Path(args[0]).name in {"ccache", "sccache", "env"}:
        raise ValueError("Compiler database must name the compiler directly")
    kept = [args[0]]
    for group in entry.operands():
        kept.extend(probe_operands(group, includes))
    return kept


@dataclass(frozen=True)
class IncludeDirectories:
    angle: tuple[Path, ...]
    quote_only: tuple[Path, ...]


@dataclass
class HeaderSearch:
    """One search per distinct command context in the current check."""
    required: dict = field(default_factory=dict)
    searches: dict = field(default_factory=dict)
    digests: dict = field(default_factory=dict)

    def directories(self, entry, extra=()):
        command = probe_command(entry, includes=True)
        key = (entry.directory, *command, *extra)
        if key not in self.searches:
            environment = {k: v for k, v in os.environ.items()
                           if k not in {"DEPENDENCIES_OUTPUT", "SUNPRO_DEPENDENCIES"}}
            compiler = command[0]
            command[0] = required_tool(compiler, directory=entry.directory)
            try:
                process = subprocess.run([*command, *extra, "-E", "-v", "-x", "c", "-"],
                                         cwd=entry.directory, input="", text=True, capture_output=True,
                                         timeout=15, env={**environment, "LC_ALL": "C"})
            except (OSError, subprocess.SubprocessError) as error:
                raise ToolError(compiler, f"Header search failed for {entry.source}: {error}") from error
            prefix, marker, tail = process.stderr.partition("#include <...> search starts here:")
            _, _, quotes = prefix.partition('#include "..." search starts here:')
            listing, end, _ = tail.partition("End of search list.")
            if process.returncode or not marker or not end:
                raise ToolError(compiler, f"Cannot determine compiler include paths for {entry.source}: "
                                f"{process.stderr[-500:]}")

            def paths(section):
                return tuple(entry.directory / line.strip() for line in section.splitlines() if line.strip())

            self.searches[key] = IncludeDirectories(angle=paths(listing), quote_only=paths(quotes))
        return self.searches[key]

    def find(self, entry, name):
        """A project requirement must be visible to an angle include."""
        return self.find_in(self.directories(entry).angle, name)

    def find_in(self, directories, name):
        """Record the first match in an ordered compiler or analyzer search."""
        for directory in directories:
            path = directory / name
            if path.is_file():
                real = path.resolve(strict=True)
                if real not in self.digests:
                    self.digests[real] = hashlib.sha256(real.read_bytes()).hexdigest()
                return path
        return None
