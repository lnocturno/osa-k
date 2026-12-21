"""Select Cppcheck profile inputs and write their compilation database."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from osa_k.integration import requirements
from osa_k.compilation.selection import select_commands


@dataclass(frozen=True)
class Profile:
    name: str
    target: Path | None
    sources: list[Path]
    skipped: str = ""


def checks_unused(policy, target, batch=1):
    return (batch == 1 and (not target or target.suffix == ".h")
            and policy["enable_unused_functions_in_full_project"])


def build_profiles(settings, selections):
    return {item.name: settings["profiles"][item.name] for item in selections if not item.skipped}


def accepts_target(scope, settings, target):
    return (
        target is None
        or any(target.is_relative_to(scope.root / root) for root in settings["roots"])
        or (
            target.suffix == ".h"
            and any(target.is_relative_to(scope.root / directory)
                    for directory in settings["shared_headers"])
        )
    )


def select_profiles(resolved, arguments):
    scope = resolved.scope
    profiles = scope.policy["profiles"]
    selected, files = arguments.profile, arguments.files
    if selected and selected not in {row["name"] for row in profiles}:
        raise ValueError(f"Unknown cppcheck profile: {selected}")
    if len(files) > 1:
        raise ValueError("Expected at most one source file")
    target = None
    if files:
        target = scope.root / files[0]
        if not scope.includes(target):
            return target, []
        target = target.resolve()
        if not target.is_file():
            raise ValueError(f"Source file does not exist: {target}")
    selections = []
    for row in profiles:
        name = row["name"]
        if selected and selected != name:
            continue
        if not accepts_target(scope, row, target):
            selections.append(Profile(name, target, [], "input belongs to another profile"))
            continue
        roots = [scope.root / root for root in row["roots"]]
        sources = ([target] if target and target.suffix == ".c" else
                   [p.resolve() for p in scope.tracked() if p.suffix == ".c"
                    and any(p.is_relative_to(root) for root in roots)])
        # A target can consist entirely of generated translation units.
        # Only the export can tell us which commands belong to it.
        tracked = resolved.settings["profiles"][name]["source_inventory"] == "tracked"
        skip = not sources and (tracked or all(scope.excludes(root) for root in roots))
        selections.append(Profile(name, target, sources, "no sources selected by policy" if skip else ""))
    if all(item.skipped for item in selections):
        raise ValueError(f"No Cppcheck inputs for profile {selected or 'all'}"
                         + (f": {target}" if target else ""))
    return target, selections


def batches(ctx, settings, target, commands, sources, *, verified, database, infer_profile):
    """Cppcheck reports coverage by filename. Keep each occurrence in a separate run."""
    profile = settings["name"]
    build = ctx.settings["profiles"][profile]
    selected, excluded = select_commands(commands, ctx.scope, target=build["target"],
                                         directories=[ctx.root / root for root in settings["roots"]],
                                         source=target if target and target.suffix == ".c" else None)
    if not selected and not (infer_profile and target and target.suffix == ".c" and verified
                             and build["source_inventory"] == "target" and not excluded):
        requested = f" ({target})" if target else ""
        raise ValueError(f"Compilation database contains no selected inputs for {profile}{requested}")
    missing = sorted(map(str, set(sources) - {cmd.source for cmd in selected}))
    if missing and build["source_inventory"] == "tracked":
        raise ValueError(f"{profile} database omits configured sources: " + ", ".join(missing))
    if missing and build["kind"] == "userspace" and not verified:
        raise ValueError(f"{profile} requires --compile-manifest to confirm inactive sources")
    ctx.sources.compilation(commands, selected, excluded, profile=profile,
                            target=build["target"], database=database, verified=verified, candidates=sources)
    requirements.headers(ctx, selected)
    groups = []
    occurrences = Counter()
    for command in selected:
        index = occurrences[command.source]
        if index == len(groups):
            groups.append([])
        groups[index].append(command)
        occurrences[command.source] += 1
    return groups, missing, excluded
