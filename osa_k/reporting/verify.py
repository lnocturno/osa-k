"""Compare a verified report with a caller's expectations, entirely offline."""

import re

from osa_k.compilation.manifest import read_manifest
from osa_k.compilation.evidence import check_extent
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
    index, records, export = read_invocation(directory)
    try:
        return check_expectations(args, index, records, export)
    except (OSError, ValueError) as error:
        raise Rejection("expectation_failed", str(error)) from error


def check_build_variables(expectations, export):
    for expectation in expectations:
        name, separator, value = expectation.partition("=")
        if not separator or not name.isascii() or not name.isidentifier():
            raise ValueError(f"Expected a build variable NAME=VALUE, got {expectation!r}")
        if not export or export["producer"]["variables"].get(name) != value:
            raise ValueError(f"Compilation export does not confirm {name}={value!r}")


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
    return {"index": index, "runs": {name: data[0] for name, data in records.items()},
            "compilation": compilation}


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
