"""Read the evidence of a finished run without loading a project checkout."""

from compression import zstd
from itertools import chain
import hashlib
import json
from pathlib import PurePosixPath

from osa_k import SCHEMA_VERSION
from osa_k.policy.schema import unique_object, validate, validate_groups
from osa_k.compilation.evidence import check_compilation
from osa_k.registry import ANALYZERS
from osa_k.execution.selection import Selection
from .findings import counts, fingerprint, occurrences
from .result import Coverage


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def evidence_hashes(directory):
    paths = ("policy.json", "sources.json", "findings.json.zst")
    return {name: digest(directory / name) for name in paths if (directory / name).is_file()}


def load(directory, name, hashes=None):
    path = directory / name
    data = path.read_bytes()
    if hashes is not None and hashlib.sha256(data).hexdigest() != hashes.get(name):
        raise ValueError(f"Evidence checksum mismatch: {path}")
    if path.suffix == ".zst":
        try:
            data = zstd.decompress(data)
        except (zstd.ZstdError, EOFError) as error:
            raise ValueError(f"Invalid compressed evidence: {path}") from error
    obj = json.loads(data, object_pairs_hook=unique_object)
    if not isinstance(obj, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return obj


def check_counts(rows, summary):
    expected = counts(rows)
    if (expected != summary or any(type(summary[key]) is not int for key in ("total", "active", "suppressed"))
            or any(type(value) is not int for value in summary["by_severity"].values())):
        raise ValueError("Inconsistent diagnostic counts")


def check_findings(run, evidence):
    rows = evidence["findings"]
    declarations = evidence["declarations"]
    if (not isinstance(rows, list) or not isinstance(declarations, dict)
            or run["findings"] != evidence["counts"]["active"]):
        raise ValueError("Inconsistent diagnostic counts")
    check_counts(rows, evidence["counts"])
    grouped = run["analyzer"] == "clang-tidy"
    if not grouped and ("native_counts" in evidence or any("occurrences" in row for row in rows)):
        raise ValueError("Unexpected grouped diagnostics")
    if grouped:
        check_counts(occurrences(rows), evidence["native_counts"])
        for row in rows:
            group = row["occurrences"]
            if (not group or row["suppressed"] != all(item["suppressed"] for item in group)
                    or row["matches"] != (group[0]["matches"] if row["suppressed"] else [])):
                raise ValueError("Inconsistent grouped diagnostic")
        rows = chain(rows, occurrences(rows))
    for row in rows:
        if (row["analyzer"] != run["analyzer"] or row["fingerprint"] != fingerprint(row)
                or not isinstance(row["severity"], str) or not row["severity"]):
            raise ValueError("Invalid diagnostic identity")
        keys = row["matches"]
        if (not isinstance(keys, list) or len(set(keys)) != len(keys)
                or bool(keys) is not row["suppressed"]
                or any(declarations[key]["rule"] != row["rule"] for key in keys)
                or any(key.startswith("compiler_warnings/") and "file" in declarations[key]
                       and declarations[key]["file"] != row["file"] for key in keys)
                or row["reason"] != (declarations[keys[0]]["reason"] if keys else None)):
            raise ValueError("Invalid diagnostic or suppression reference")


def read_run(directory, analyzer, run):
    if run.get("outcome") not in {"clean", "findings", "skipped"}:
        raise ValueError(f"Expected a finished, complete {analyzer} run in {directory}")
    hashes = run.get("evidence_sha256")
    if not isinstance(hashes, dict):
        raise ValueError(f"{analyzer} run.json requires an evidence_sha256 object with evidence checksums")
    sources = load(directory, "sources.json", hashes)
    findings = load(directory, "findings.json.zst", hashes)
    policy = load(directory, "policy.json", hashes)
    for record in (run, sources, findings):
        if (type(record.get("schema_version")) is not int or record["schema_version"] != SCHEMA_VERSION
                or record["analyzer"] != analyzer):
            raise ValueError(f"Expected {analyzer} evidence version {SCHEMA_VERSION}")
    coverage = run["coverage"]
    skipped = run["outcome"] == "skipped"
    if coverage is not None:
        validate(coverage, {"unit": str, "selected": int, "completed": int, "excluded": int,
                            "failed": int}, "coverage")
        measured = Coverage(coverage["unit"], coverage["selected"], coverage["completed"], coverage["excluded"])
        if measured.record() != coverage or measured.failed or skipped != (measured.selected == 0):
            raise ValueError("Run status and coverage disagree")
    elif not skipped and not header_filter(run):
        raise ValueError("Missing coverage for completed analysis")
    if (not isinstance(run["project"], str) or not run["project"]
            or policy["analyzer"] != analyzer or policy["project"]["name"] != run["project"]
            or coverage != sources["coverage"] or (skipped and findings["findings"])
            or any(type(run[key]) is not int for key in ("status", "driver_status", "findings"))
            or run["driver_status"] != run["status"] or run["failures"] != []
            or run["status"] != int(bool(run["findings"]))
            or (run["outcome"] == "findings") != bool(run["findings"])):
        raise ValueError("Run, policy, source inventory and diagnostic counts disagree")
    check_findings(run, findings)
    return run, sources, findings, policy


def header_filter(run):
    files = run["selection"].get("resolved_files", [])
    return (run["outcome"] != "skipped" and ANALYZERS[run["analyzer"]].family == "kbuild"
            and len(files) == 1 and files[0].endswith(".h"))


def validate_selection(spec, run, sources):
    """Compare the coordinator's request with the worker's resolved selection."""
    if sources.get("selection") != run["selection"]:
        raise ValueError("Run and worker selections disagree")
    request = Selection.read(run["selection"], spec)
    if spec.name == "checkpatch":
        from osa_k.analyzers.checkpatch.audit import validate_selection as checkpatch_selection
        checkpatch_selection(run, sources)
        return
    if spec.name == "coccicheck":
        basis = "requested" if request.files else "tracked"
    else:
        basis = "build" if run["coverage"] or header_filter(run) else "unknown"
    if sources["basis"] != basis:
        raise ValueError("Analysis mode and source inventory disagree")


def full_scan(run, sources, policy):
    if run["selection"] != {"mode": "full"} or run["outcome"] == "skipped":
        return False
    if "compilation" in run and not run["compilation"]["manifest"]:
        return False
    if run["analyzer"] == "cppcheck":
        observed = {row["profile"] for row in sources["compilation"]["inputs"] if row["selected"]}
        return observed == set(policy["tool_setup"]["profiles"])
    return True


def check_warning_actions(declarations, sources):
    """Only completed primary inputs can support an unused warning exception."""
    completed = set(sources["completed"] or [])
    for key, entry in declarations.items():
        if not (key.startswith("compiler_warnings/") and "file" in entry):
            if "eligible_actions" in entry:
                raise ValueError(f"Unexpected eligible_actions for {key}")
            continue
        count = entry.get("eligible_actions")
        if (entry["scope"] != "file" or type(count) is not int or count < 0
                or count and (entry["file"] not in completed or count > sources["coverage"]["completed"])):
            raise ValueError(f"Invalid eligible_actions for {key}")


def check_groups(run, sources, policy):
    groups = policy["configured_policy"]["required_coverage"]
    validate_groups(groups)
    if run["selection"] != {"mode": "full"}:
        return
    completed = [PurePosixPath(name) for name in sources["completed"] or []]
    missing = [name for name, patterns in groups.items()
               if not any(path.full_match(pattern) for path in completed for pattern in patterns)]
    if missing:
        raise ValueError("Required coverage missing: " + ", ".join(missing))


def check_source_paths(sources):
    for field in ("selected", "excluded", "completed"):
        paths = sources[field]
        if paths is not None and (not isinstance(paths, list) or paths != sorted(set(paths))
                                  or any(not name or PurePosixPath(name).is_absolute()
                                         or ".." in PurePosixPath(name).parts for name in paths)):
            raise ValueError(f"Invalid source inventory: {field}")
    selected = set(sources["selected"] or [])
    if (selected.intersection(sources["excluded"] or [])
            or not selected.issuperset(sources["completed"] or [])):
        raise ValueError("Source selection and completion disagree")


def check_build(spec, run, sources, policy):
    if spec.family == "kbuild" and run["outcome"] != "skipped":
        from osa_k.analyzers.sparse_smatch.coverage import verify_steps
        verify_steps(sources, policy)
    elif "kbuild" in sources:
        raise ValueError("Unexpected Kbuild evidence")
    if spec.family == "compilation":
        if run["coverage"] and "compilation" not in sources:
            raise ValueError("Missing compilation evidence")
        if "compilation" in sources:
            check_compilation(run, sources, policy)
    elif "compilation" in run or "compilation" in sources:
        raise ValueError("Unexpected compilation request")


def validate_snapshot(data):
    run, sources, findings, policy = data
    spec = ANALYZERS[run["analyzer"]]
    if run["coverage"] and run["coverage"]["unit"] not in spec.coverage_units:
        raise ValueError("Report and analyzer coverage units disagree")
    check_source_paths(sources)
    validate_selection(spec, run, sources)
    check_groups(run, sources, policy)
    check_build(spec, run, sources, policy)
    if spec.name == "coccicheck" and run["outcome"] != "skipped":
        from osa_k.analyzers.coccicheck.limits import validate_limits
        validate_limits(sources, run["coverage"], policy)
    elif "coccinelle" in sources:
        raise ValueError("Unexpected Coccinelle data")
    if spec.name == "cppcheck":
        from osa_k.analyzers.cppcheck.system_headers import verify_external_advice
        verify_external_advice(sources, findings, policy)
    if spec.name == "clang-tidy":
        check_warning_actions(findings["declarations"], sources)
    return data


def snapshot(directory, analyzer, *, run, require_coverage=False):
    """Check one saved run or the coordinator's pending terminal record."""
    try:
        data = validate_snapshot(read_run(directory, analyzer, run))
        if analyzer == "cppcheck":
            from osa_k.analyzers.cppcheck.call_evidence import verify_context
            verify_context(directory, *data)
        if require_coverage and (run["outcome"] == "skipped" or not run["coverage"]):
            raise ValueError(f"{run['analyzer']}: positive coverage required, no inputs checked")
        return data
    except (AttributeError, IndexError, KeyError, TypeError) as error:
        raise ValueError(f"Invalid report data: {error}") from error
