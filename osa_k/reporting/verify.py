"""Compare a verified report with a caller's expectations, entirely offline."""

import re

from osa_k.compilation.manifest import check_build_variables, read_manifest
from osa_k.compilation.evidence import check_extent
from .diagnostics import diagnostic_summary
from .metadata import clean_worktree
from .snapshot import full_scan
from .invocation import Rejection, read_invocation


def check_probe(probe, expected, label):
    if (not isinstance(probe, dict) or type(probe.get("status")) is not int
            or probe["status"] != 0 or probe.get("output") != expected):
        raise ValueError(f"Report does not confirm {label} {expected!r}")


def verify(args):
    from .archive import report_directory
    with report_directory(args.run) as directory:
        return verify_directory(args, directory)


def verify_directory(args, directory):
    try:
        index, records, export = read_invocation(
            directory, summarize=lambda evidence: diagnostic_summary(evidence, args.examples))
        try:
            return check_expectations(args, index, records, export)
        except (OSError, ValueError) as error:
            raise Rejection("expectation_failed", str(error)) from error
    except (AttributeError, IndexError, KeyError, TypeError) as error:
        raise Rejection("invalid", f"Invalid invocation data: {error}") from error


def check_database(args, index, records, export):
    if args.expect_database is not None:
        # All consumers have already been checked to share one export.
        request = next((data[0]["compilation"] for data in records.values() if "compilation" in data[0]), None)
        if not request or request["origin"] != "supplied" or request["database"] != args.expect_database:
            raise ValueError("Unexpected supplied database path")
    if args.compile_manifest:
        expected = read_manifest(args.compile_manifest, index["project"])
        if not export or export["binding_sha256"] != expected["binding_sha256"]:
            raise ValueError("Report does not match the compilation export")
    check_build_variables(args.expect_build, export)
    if export:
        producer = export["producer"]
        for name, commit in (("project", args.commit), ("kit", args.kit_commit)):
            if commit and producer[name]["commit"] != commit:
                raise ValueError(f"Compilation producer {name} revision mismatch")
            if args.require_clean_worktrees and not producer[name]["clean"]:
                raise ValueError(f"Expected clean compilation producer {name} worktree")


def check_expectations(args, index, records, export):
    if args.analyzer is not None and args.analyzer != index["requested"]:
        raise ValueError(f"Expected invocation of {args.analyzer}")
    if args.expect_status is not None and args.expect_status != index["status"]:
        raise ValueError("Process exit and invocation status disagree")
    check_database(args, index, records, export)
    for data in records.values():
        verify_record(args, data)
    compilation = {key: export[key] for key in ("scope", "binding_sha256", "producer")} if export else None
    return dict(index=index, runs={name: summary(data) for name, data in records.items()}, compilation=compilation)


def revision(probe, worktree):
    commit = probe["output"]
    if (type(probe["status"]) is not int or probe["status"] != 0
            or not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", commit)):
        commit = None
    return dict(commit=commit, clean=clean_worktree(worktree))


def measurements(timing):
    """Keep aggregate phases and the three longest individual tasks."""
    phases, tasks = {}, []
    for key, value in timing.items():
        if key == "rules":
            tasks.extend(dict(kind="rule", name=row["rule"], wall_seconds=row["wall_seconds"])
                         for row in value)
        elif key == "batches":
            tasks.extend(dict(kind="batch", name=f"{row['profile']} batch {row['batch']}",
                              wall_seconds=row["wall_seconds"]) for row in value)
        else:
            phases[key] = value
    return phases, sorted(tasks, key=lambda row: row["wall_seconds"], reverse=True)[:3]


def summary(data):
    """Return only caller-facing provenance, measurements and verified results."""
    run, _, diagnostics, _ = data
    info, kit = run["project_info"], run["osa_k"]
    phases, slowest = measurements(run["timing"])
    fields = ("schema_version", "invocation_id", "project", "analyzer", "cwd", "config_dir",
              "selection", "status", "outcome", "coverage", "findings")
    return dict({key: run[key] for key in fields}, diagnostics=diagnostics,
                project_info=dict(revision(run["commit"], info["worktree"]), metadata=info["metadata"]),
                osa_k=revision(kit, kit["worktree"]), timing=phases, slowest_operations=slowest)


def check_identity(args, run, selection):
    for label, expected, actual in (
        ("project", args.project, run["project"]),
        ("mode", args.mode, selection["mode"]),
        ("base", args.base, selection.get("base")),
    ):
        if expected is not None and expected != actual:
            raise ValueError(f"Expected {label} {expected!r}, got {actual!r}")
    for key, expected in (("commit", args.commit), ("osa_k", args.kit_commit)):
        if expected is not None:
            if not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", expected):
                raise ValueError(f"Expected a full commit ID for {key}")
            check_probe(run.get(key), expected, key)


def verify_record(args, data):
    run, sources, _, policy = data
    if args.require_coverage and (run["outcome"] == "skipped" or not run["coverage"]):
        raise ValueError(f"{run['analyzer']}: positive coverage required")
    selection = run["selection"]
    check_identity(args, run, selection)
    try:
        if args.require_clean_worktrees:
            for key in ("project_info", "osa_k"):
                if not clean_worktree(run[key]["worktree"]):
                    raise ValueError(f"Report does not confirm clean {key} worktree")
        if args.require_full and not full_scan(run, sources, policy):
            if "compilation" in run and not run["compilation"]["manifest"]:
                raise ValueError("A full scan requires a managed export or --compile-manifest")
            raise ValueError("Expected a complete scan without selectors covering all configured profiles")
        if args.require_profile is not None or args.require_scope is not None:
            check_extent(run, sources, policy, args.require_profile, args.require_scope)
    except (AttributeError, IndexError, KeyError, TypeError) as error:
        raise ValueError(f"Invalid report or export data: {error}") from error
