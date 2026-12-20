"""Adapt compiler actions for Clang without replacing include or ABI context."""

from functools import lru_cache
import re
import subprocess
from pathlib import Path

from osa_k.integration import requirements
from osa_k.compilation.command import compiler_output, gcc_parameter
from osa_k.compilation.request import acquire
from osa_k.compilation.selection import select_commands

# These GCC switches affect code generation, diagnostics or another analyzer.
# Every removal is recorded; unknown switches must reach Clang and fail visibly.
GCC_ONLY = re.compile(
    r"^(?:-mpreferred-stack-boundary=\d+|-mindirect-branch=(?:thunk|thunk-extern|keep)|"
    r"-mskip-rax-setup|-mindirect-branch-cs-prefix|-mindirect-branch-register|-fno-allow-store-data-races|-fzero-init-padding-bits=all|"
    r"-fdiagnostics-show-context=\d+|-fmin-function-alignment=\d+|-fconserve-stack|"
    r"-f(?:no-)?analyzer|-fsanitize=bounds-strict|-falign-jumps=\d+|"
    r"-fno-inline-functions-called-once|-mrecord-mcount)$"
)


# KASAN code generation settings. Keep the sanitizer mode for the frontend.
KASAN_PARAMETER = re.compile(
    r"asan-(?:(?:globals|stack|instrument-allocas|kernel-mem-intrinsic-prefix)=[01]"
    r"|instrumentation-with-call-threshold=[0-9]+)"
)
SHADOW_OFFSET = re.compile(r"-fasan-shadow-offset=(?:0[xX][0-9a-fA-F]+|[0-9]+)")


def kernel_roots(entry, root):
    """Identify actual kernel trees from Kbuild's forced includes, not path globs."""
    arguments = entry["arguments"]
    if entry.get("kind") == "userspace" or "-D__KERNEL__" not in arguments:
        return []
    found = set()
    for index, arg in enumerate(arguments[:-1]):
        if arg != "-include":
            continue
        header = (Path(entry["directory"]) / arguments[index + 1]).resolve()
        if not header.as_posix().endswith(("/include/linux/kconfig.h",
                                           "/include/linux/compiler_types.h")):
            continue
        tree = header.parents[2]
        if (header.is_file() and (tree / "Makefile").is_file()
                and not tree.is_relative_to(root.resolve())):
            found.add(tree)
    # A separate Kbuild output directory owns generated headers.
    for index, arg in enumerate(arguments):
        value = arguments[index + 1] if arg == "-I" and index + 1 < len(arguments) else (
            arg[2:] if arg.startswith("-I") else "")
        if not value:
            continue
        include = (Path(entry["directory"]) / value).resolve()
        for tree in (include, *include.parents):
            if ((tree / "include/config/kernel.release").is_file()
                    and (tree / "Makefile").is_file()
                    and not tree.is_relative_to(root.resolve())):
                found.add(tree)
                break
    return sorted(found)


EQUIVALENTS = {
    "-mpreferred-stack-boundary=2": "-mstack-alignment=4",
    "-mpreferred-stack-boundary=3": "-mstack-alignment=8",
    "-mindirect-branch=thunk-extern": "-mretpoline-external-thunk",
    "-fsanitize=bounds-strict": "-fsanitize=array-bounds",
    "-Wimplicit-fallthrough=5": "-Wimplicit-fallthrough",
}


@lru_cache(maxsize=64)
def compiler_target(compiler, cwd):
    try:
        result = subprocess.run([compiler, "-dumpmachine"], cwd=cwd, timeout=15, capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"Cannot determine compiler target for {compiler}: {error}") from error
    target = result.stdout.strip()
    if result.returncode or not re.fullmatch(r"[a-zA-Z0-9_.+-]+", target):
        raise ValueError(f"Cannot determine compiler target for {compiler}: {result.stderr.strip()}")
    return "--target=" + target


def implicit_target(command, groups):
    compiler = command.arguments[0]
    if Path(compiler).name in {"ccache", "sccache"}:
        compiler = command.arguments[1]
    if (re.fullmatch(r".+-(?:gcc|clang|cc)(?:-[0-9.]+)?", Path(compiler).name)
            and not any(g[0] in {"-target", "--target"} or g[0].startswith("--target=") for g in groups)):
        return compiler_target(compiler, command.directory)
    return None


def removal_reason(group):
    arg = group[0]
    if compiler_output(arg):
        return "compiler output/dependencies"
    if arg.startswith("-Wl,"):
        return "linker option"
    if KASAN_PARAMETER.fullmatch(gcc_parameter(group) or "") or SHADOW_OFFSET.fullmatch(arg):
        return "GCC sanitizer instrumentation"
    if GCC_ONLY.fullmatch(arg):
        return "GCC-only non-analysis switch"
    return None


def adapt(command, policy):
    headers = list(policy.headers(command.source, command.target))
    builtin = any(header.get("builtin_headers") for header in headers)
    kept, removed, added = [], [], []
    groups = list(command.operands())
    if flag := implicit_target(command, groups):
        kept.append(flag)
        added.append({"arguments": [flag], "reason": "Compiler target"})
    for group in groups:
        arg = group[0]
        if builtin and arg == "-nobuiltininc":
            raise ValueError(f"{command.source}: -nobuiltininc conflicts with requested Clang builtin headers")
        if builtin and arg == "-nostdinc":
            # Let this frontend locate its own builtins. Keep system library headers disabled.
            reason = "Allow Clang builtin headers only for the selected project model"
            removed.append({"arguments": [arg], "reason": reason})
            kept.append("-nostdlibinc")
            added.append({"arguments": ["-nostdlibinc"], "reason": reason})
        elif arg in EQUIVALENTS:
            replacement = EQUIVALENTS[arg]
            kept.append(replacement)
            removed.append({"arguments": list(group), "reason": "GCC option translated to Clang"})
            added.append({"arguments": [replacement], "reason": f"Equivalent of {arg}"})
        elif reason := removal_reason(group):
            removed.append({"arguments": list(group), "reason": reason})
        else:
            kept.extend(group)
    for header in headers:
        flags = ["-include", str(policy.root / header["path"])]
        kept.extend(flags)
        added.append({"arguments": flags, "reason": header["reason"]})
    return {"file": str(command.source), "directory": str(command.directory),
            "command_index": command.index, "target": command.target,
            "original": list(command.arguments), "arguments": kept, "removed": removed, "added": added}


def prepare_inputs(ctx, tool, result, arguments):
    """Use one selection algorithm for supplied and freshly exported databases."""
    root = ctx.root
    target = result["scope"] = (arguments.scope or "all")
    ctx.compilation.verify({target: {"target": target}})
    scope = ctx.scope
    result["context"] = ctx.compilation.origin + " compilation database"
    databases = acquire(ctx, result)
    if not databases:
        raise ValueError("Incomplete compiler context: " + ", ".join(result["failures"]))
    database = databases[target]
    result["database_scope"] = database.scope
    commands = database.commands
    configured = {command.source for command in commands}
    tracked = {path.resolve() for path in scope.tracked() if path.suffix == ".c"}
    actions, excluded = select_commands(commands, scope, target=None if target == "all" else target)
    result["selected"] = [str(command.source) for command in actions]
    result["excluded"] = [str(command.source) for command in excluded]
    result["unconfigured"] = sorted(map(str, tracked - configured))
    result["other_targets"] = sorted(set(map(str, tracked & configured)) - set(result["selected"]))
    ctx.sources.compilation(commands, actions, excluded, target=target, database=database.scope,
                            verified=database.verified, candidates=tracked)
    if target == "all" and ctx.project.ops.targets:
        empty = ctx.project.ops.targets.keys() - {cmd.target for cmd in actions}
        if empty:
            raise ValueError(f"Compilation database contains no selected C inputs for build targets: {sorted(empty)}")
    if not actions and (result["unconfigured"] or target != "all"):
        raise ValueError(f"Compilation database contains no selected C inputs for {tool}")

    requirements.headers(ctx, actions)
    selected = [adapt(command, ctx.policy) for command in actions]
    for entry in selected:
        entry["kind"] = ctx.project.ops.targets.get(entry["target"])
        entry["kernel_roots"] = list(map(str, kernel_roots(entry, root)))
    result["kernel_roots"] = sorted({tree for row in selected for tree in row["kernel_roots"]})
    result["jobs"] = ctx.jobs
    return selected


def probe(ctx, selection):
    if ctx.compilation.database:
        prepare_inputs(ctx, ctx.policy.name, {"failures": []}, selection)
    return {}


def profiles(project, resolved, arguments):
    target = (arguments.scope or "all")
    if target != "all" and target not in project.ops.targets:
        raise ValueError(f"Invalid compilation scope: {target}")
    return {target: {"target": target}}
