"""Adapt compiler arguments and kernel configuration for Cppcheck."""

from dataclasses import dataclass
import json
import re
from pathlib import Path

from osa_k.compilation.command import CompileCommand
from osa_k.compilation.headers import INCLUDE_FLAGS


def defines(header: Path) -> list[str]:
    return ["-D" + match[1] + "=" + match[2] for match in
            re.finditer(r"^#define (\S+) ?(.*)$", header.read_text(), re.MULTILINE)]


def include_directories(entry, include_args=()):
    """Cppcheck imports one -I list, including the compiler's quote-only directories."""
    groups = {flag: [] for flag in INCLUDE_FLAGS}
    for argument, *rest in entry.operands():
        if argument.startswith(INCLUDE_FLAGS):
            flag = next(flag for flag in INCLUDE_FLAGS if argument.startswith(flag))
            path = argument[len(flag):] or rest[0]
            groups[flag].append((entry.directory / path).resolve())
    profile = [entry.directory / arg[2:] for arg in include_args]
    return profile + [path for paths in groups.values() for path in paths]


@dataclass
class AdaptedInput:
    entry: CompileCommand
    flags: list[str]
    includes: list[Path]
    forced: list[Path]
    headers: set[Path]
    kernel_roots: set[Path]

    def retained(self, path):
        return not any(path.is_relative_to(kernel) for kernel in self.kernel_roots)


def plan_input(entry, module):
    directory = entry.directory
    kept = []
    headers = set()
    includes = include_directories(entry)
    forced = []
    kernel_roots = set()
    for group in entry.operands():
        argument = group[0]
        if argument in ("-D", "-U"):
            kept.append(argument + group[1])
        elif argument.startswith(("-D", "-U")):
            kept.append(argument)
        elif argument == "-include":
            header = (directory / group[1]).resolve()
            forced.append(header)
            if module and header.name == "kconfig.h" and header.parent.name == "linux":
                kernel_roots.add(header.parents[2])
                headers.add(header.parent.parent / "generated/autoconf.h")
    if module:
        for include in includes:
            for name in ("generated/autoconf.h", "generated/uapi/linux/version.h"):
                if (include / name).is_file():
                    headers.add(include / name)
                    kernel_roots.add(include.parent)
    return AdaptedInput(entry, kept, includes, forced, headers, kernel_roots)


def plan(entries, *, module):
    """Resolve paths once before auditing declarations and launching any batch."""
    return [plan_input(entry, module) for entry in entries]


def adapt(inputs, output: Path, *, compiler=None, overlays=None):
    result, definitions = [], {}
    omitted, configurations = set(), set()
    for item in inputs:
        entry, headers = item.entry, item.headers
        kept = list(item.flags)
        paths = [("-I", path) for path in item.includes]
        if overlays:
            paths.extend(("-I", path) for path in overlays.get(entry, ()))
        paths.extend(("-include", path) for path in item.forced)
        for option, path in paths:
            if item.retained(path):
                kept.extend((option, str(path)))
            else:
                omitted.add(str(path))
        configurations.update(map(str, headers))
        # Analyze project code with the selected configuration, not kernel header bodies.
        # Keep their CONFIG_* and version macros, which select real compatibility paths.
        for header in headers:
            if header not in definitions:
                definitions[header] = defines(header)
        config = [define for header in sorted(headers) for define in definitions[header]]
        context = compiler.get(entry) if compiler else None
        if context:
            config = [*context["definitions"], "-std=" + context["standard"], *config]
        result.append({"directory": str(entry.directory), "file": str(entry.source),
                       "arguments": ["cc", *config, *kept, "-c", str(entry.source)]})
    if not result:
        raise ValueError("compilation database contains no selected C inputs")
    with output.open("w") as stream:
        json.dump(result, stream, separators=(",", ":"))
    return {"omitted_kernel_paths": sorted(omitted),
            "configuration_headers": sorted(configurations)}
