"""Match the expected Kbuild steps to checker evidence and count covered inputs."""

import re
from collections import Counter
from pathlib import Path

from osa_k.policy.schema import validate, validate_paths
from osa_k.reporting.result import Coverage


def select_sources(ctx, target):
    """Use project-relative names across all build steps."""
    scope = ctx.scope
    if target:
        path = (ctx.root / target).resolve()
        if not any(path.is_relative_to(module) for module in ctx.modules):
            print(f"Skipping non-module input: {target}")
            return []
        if not path.is_file() or path.suffix not in {".c", ".h"}:
            raise ValueError(f"Not a C source or header: {target}")
        paths = [path] if scope.includes(ctx.root / target) else []
    else:
        paths = scope.tracked()
    return sorted({path.relative_to(ctx.root).as_posix() for path in map(Path.resolve, paths)
                   if any(path.is_relative_to(module) for module in ctx.modules)})


def coverage(ctx, module, log, records):
    """Match the configured Kbuild's multiset, not all tracked C files."""
    active = Counter(row["file"] for row in records if not row["skipped"])
    announced = Counter()
    failures = []
    for line in log.read_text(errors="replace").splitlines():
        match = re.fullmatch(r"\s+CHECK\s+(?:\[M\]\s+)?(.+?\.c)\s*", line)
        if not match:
            if re.match(r"\s+CHECK\s+", line):
                failures.append(f"Unrecognized Kbuild step: {line.strip()}")
            continue
        name = match[1]
        path = module / name
        # Generated metadata and policy-excluded components are intentional gaps.
        if not path.resolve().is_relative_to(module):
            failures.append(f"CHECK outside module {module}: {name}")
            continue
        if ctx.scope.input_exclusion(path):
            continue
        announced[str(path.resolve())] += 1
    for name in (announced - active).elements():
        failures.append(f"Missing checker record for CHECK: {name}")
    for name in (active - announced).elements():
        failures.append(f"Checker record without a Kbuild CHECK step: {name}")
    if not announced:
        failures.append("analysis did not run (no Kbuild CHECK steps in scope)")
    return announced, failures


def summarize(ctx, files, records, probes, failures, announced, *, explicit):
    # A missing record is a coverage failure, not evidence that a source was inactive.
    observed = announced.keys() | {row["file"] for row in records}
    not_built = [
        name for name in files
        if name.endswith(".c") and str(ctx.root / name) not in observed
    ]
    requested = ctx.root / files[0] if explicit and files[0].endswith(".c") else None
    completed_calls = Counter(row["file"] for row in records
                              if not row["skipped"] and row["state"] == "complete"
                              and row["returncode"] == 0 and not row.get("frontend_failed"))
    physical = announced & completed_calls
    if physical != announced and not failures:
        failures.append("Unfinished physical Kbuild checker calls")
    selected = {str(ctx.root / name) for name in files if name.endswith(".c")}
    expected = Counter({name: count for name, count in announced.items() if name in selected})
    if requested:
        expected[str(requested)] = max(1, announced[str(requested)])
    checked = expected & physical
    excluded = [row["file"] for row in records if row["skipped"]] if not explicit else []
    inactive = [ctx.root / name for name in not_built]
    ctx.sources.actions(expected.elements(), checked.elements(), [*inactive, *excluded])
    measured = Coverage("translation_unit", expected.total(), checked.total(), len(excluded))
    if not expected and not explicit:
        failures.append("Kbuild did not check any selected C source")
    completed = ctx.sources.completed
    skipped = Counter(row["skipped"] for row in records if row["skipped"])
    return not_built, measured, {
        "physical_completed": physical.total(),
        "selected_units": measured.selected,
        "completed_units": measured.completed,
        "completed_files": len(completed),
        "requested_file_completed": (
            requested.relative_to(ctx.root).as_posix() in completed if requested else None
        ),
        "selected_headers": sum(name.endswith(".h") for name in files),
        "skipped": dict(skipped),
        "probes": len(probes),
        "record_failures": len(failures),
        "checker_failures": sum(
            row["returncode"] not in (None, 0) for row in [*records, *probes]
        ),
    }


def verify_steps(sources, policy):
    """Reconcile announcements and checker calls independently for every module."""
    steps = sources.get("kbuild")
    validate(steps, [{"module": str, "announced": [str],
                      "calls": [{"file": str, "directory": str, "completed": bool}]}], "kbuild")
    if [step["module"] for step in steps] != policy["project"].get("modules", ["."]):
        raise ValueError("Kbuild steps do not match configured modules")
    observed = Counter()
    for step in steps:
        names = step["announced"]
        validate_paths("kbuild", names)
        if not names or any(not Path(name).is_relative_to(step["module"]) or not name.endswith(".c")
                            for name in names):
            raise ValueError("Invalid Kbuild announcements")
        if (Counter(names) != Counter(row["file"] for row in step["calls"])
                or any(not Path(row["directory"]).is_absolute() or not row["completed"] for row in step["calls"])):
            raise ValueError("Incomplete Kbuild checker evidence")
        observed.update(names)
    selected = sources["selected"]
    if (selected != sources["completed"] or not observed.keys() >= set(selected)
            or sources["coverage"] and sum(observed[name] for name in selected) != sources["coverage"]["completed"]):
        raise ValueError("Kbuild sources and completion counts disagree")
