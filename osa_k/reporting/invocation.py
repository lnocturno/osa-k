"""One exclusive directory and one terminal index for a complete CLI invocation."""

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import sys
import uuid

from osa_k import SCHEMA_VERSION
from osa_k.compilation.evidence import check_export
from osa_k.compilation.manifest import read_manifest, verify_commands
from osa_k.runtime.timing import measure, validate_timing
from osa_k.runtime.files import output_directory, output_parent, write_record
from .result import validate_failures
from .snapshot import digest, load


def check_destination(directory, protected, *, tools=(), compilation=False):
    """Check all directories the invocation owns before the first mkdir."""
    if not protected:
        return
    # mkdir(parents=True) can create a path component even before "..".
    created = {path.resolve() for path in directory.parents}
    output = directory.resolve()
    if compilation:
        created.add(output / "compilation")
    artifacts = []
    for tool in tools:
        reports = output / "reports"
        created.update((reports, reports / tool))
        artifacts.append(reports / tool / "artifacts")
    for path in sorted(protected):
        if path in created or output.is_relative_to(path) or any(path.is_relative_to(d) for d in artifacts):
            raise ValueError(f"Report directory would create a missing source root: {path}")


class Rejection(ValueError):
    def __init__(self, state, message, failures=()):
        super().__init__(message)
        self.state = state
        self.failures = failures


@dataclass(frozen=True)
class Invocation:
    directory: Path
    project: str
    requested: str
    analyzers: tuple[str, ...]
    invocation_id: str
    timing: dict = field(default_factory=dict)

    @classmethod
    def create(cls, project, tools, *, requested=None, directory=None, compilation=False):
        root = project.paths.root
        protected = project.protected_roots()
        if directory is None:
            check_destination(output_parent(root, "reports"), protected)
            directory = output_directory(root, "reports")
        else:
            directory = directory.absolute()
            check_destination(directory, protected, tools=tools, compilation=compilation)
            directory.mkdir(mode=0o700, parents=True, exist_ok=False)
            directory = directory.resolve()
            if directory.is_relative_to(root):
                (directory / ".gitignore").write_text("*\n")
        (directory / "reports").mkdir()
        print(f"Run directory: {directory}", flush=True)
        requested = requested or (tools[0] if len(tools) == 1 else "all")
        return cls(directory, project.spec.name, requested, tuple(tools), uuid.uuid4().hex)

    @property
    def plan(self):
        return dict(project=self.project, requested=self.requested, analyzers=self.analyzers,
                    invocation_id=self.invocation_id)

    @property
    def identity(self):
        return dict(project=self.project, invocation_id=self.invocation_id,
                    plan_sha256=hashlib.sha256(json.dumps(self.plan, sort_keys=True).encode()).hexdigest())

    def report(self, name):
        return self.directory / "reports" / name

    def publish(self, status):
        reports = []
        for name in self.analyzers:
            directory = self.report(name)
            path = directory / "run.json"
            if not path.is_file():
                continue
            run = load(directory, "run.json")
            if status in (130, 143) and (run["outcome"] is None or run["status"] is None):
                # Cancellation may have interrupted the final run.json replacement.
                continue
            reports.append(dict(analyzer=name, directory=f"reports/{name}", sha256=digest(path),
                                outcome=run["outcome"], status=run["status"]))
        record = dict(schema_version=SCHEMA_VERSION, timing=self.timing, **self.plan, status=status, reports=reports)
        if status in (0, 1):
            try:
                with measure(self.timing, "verification"):
                    validate_invocation(self.directory, {**record, "analyzers": list(self.analyzers)})
            except (OSError, ValueError) as error:
                print(f"Invalid invocation evidence: {error}", file=sys.stderr)
                record["status"] = 2
        write_record(self.directory / "result.json", record)
        return record["status"]


def regular(path, *, folder=False):
    if not (path.is_dir(follow_symlinks=False) if folder else path.is_file(follow_symlinks=False)):
        raise ValueError(f"Missing, symlinked or invalid report path: {path}")


def read_invocation(directory, *, findings_for=None, summarize=None):
    """Validate each report and reduce its findings before reading the next member."""
    regular(directory, folder=True)
    regular(directory / "result.json")
    return validate_invocation(directory, load(directory, "result.json"),
                               findings_for=findings_for, summarize=summarize)


def check_index(directory, index):
    from osa_k.policy.schema import IDENTIFIER, validate
    from osa_k.registry import ANALYZERS

    regular(directory / "reports", folder=True)
    validate(index, dict(schema_version=int, timing=dict, invocation_id=str, project=str, requested=str,
                         analyzers=[str], status=int, reports=[dict(analyzer=str, directory=str,
                         sha256=str, outcome=str, status=int)]), "result.json")
    validate_timing(index["timing"])
    tools = index["analyzers"]
    request = index["requested"]
    invocation = Invocation(directory, index["project"], request, tuple(tools), index["invocation_id"])
    if (index["schema_version"] != SCHEMA_VERSION or not tools
            or not re.fullmatch("[a-f0-9]{32}", invocation.invocation_id)
            or not re.fullmatch(IDENTIFIER, invocation.project)
            or tools != [name for name in ANALYZERS if name in tools]
            or request != "all" and tools != [request]):
        raise ValueError("Invalid invocation identity or analyzer plan")
    if index["status"] in (130, 143):
        raise Rejection("interrupted", f"Interrupted invocation (exit {index['status']})")
    if ([row["analyzer"] for row in index["reports"]] != tools
            or sorted(p.name for p in (directory / "reports").iterdir()) != sorted(tools)):
        raise ValueError("Missing, unexpected or duplicate analyzer reports")
    return invocation


def read_entry(invocation, entry):
    name = entry["analyzer"]
    if entry["directory"] != f"reports/{name}":
        raise ValueError(f"Invalid report directory for {name}")
    folder = invocation.report(name)
    regular(folder, folder=True)
    regular(folder / "run.json")
    run = load(folder, "run.json", {"run.json": entry["sha256"]})
    if any(run.get(key) != value for key, value in {
        **invocation.identity, "analyzer": name, "status": entry["status"], "outcome": entry["outcome"],
    }.items()):
        raise ValueError("Report and invocation disagree")
    validate_timing(run.get("timing"), driver=True)
    return folder, run


def check_incomplete(folder, name, run, status):
    validate_failures(run.get("failures"))
    if (type(run.get("schema_version")) is not int or run["schema_version"] != SCHEMA_VERSION
            or status != 2 or not run["failures"]):
        raise ValueError(f"Inconsistent incomplete result for {name}")
    hashes = run.get("evidence_sha256", {})
    if not isinstance(hashes, dict) or hashes.keys() - {"policy.json", "sources.json", "findings.json.zst"}:
        raise ValueError("Invalid evidence inventory")
    for file in hashes:
        regular(folder / file)
        if digest(folder / file) != hashes[file]:
            raise ValueError(f"Evidence checksum mismatch: {file}")
    return [dict(analyzer=name, **item) for item in run["failures"]]


def shared_request(consumers):
    inputs = [data[0]["compilation"] for data in consumers.values()]
    if any(not isinstance(item, dict) for item in inputs):
        raise ValueError("Invalid compiler request")
    binding = ("origin", "database", "manifest")
    if any(any(item.get(k) != inputs[0].get(k) for k in binding) for item in inputs):
        raise ValueError("Different compiler exports in one invocation")
    for kind in ("database", "command_targets", "binding"):
        values = {value for _, sources, _, _ in consumers.values()
                  for key, value in sources["input_sha256"].items() if key.startswith(f"{kind}/")}
        if len(values) > 1:
            raise ValueError(f"Different compiler {kind} digests in one invocation")
    return inputs[0]


def check_exports(directory, index, records):
    consumers = {name: data for name, data in records.items() if "compilation" in data[0]}
    if not consumers:
        return None
    request = shared_request(consumers)
    if not request["manifest"]:
        return None
    shared = directory / "compilation"
    manifest = shared / "export.json"
    regular(shared, folder=True)
    regular(manifest)
    if request["origin"] == "shared":
        database = shared / "compile_commands.json"
        regular(database)
        export = verify_commands(database, manifest, index["project"], None)
        if export.get("consumers") != sorted(consumers) or export["database"] != request["database"]:
            raise ValueError("Inconsistent shared compilation export")
    else:
        export = read_manifest(manifest, index["project"])
    for run, sources, _, policy in consumers.values():
        try:
            check_export(export, run, sources, policy)
        except (KeyError, TypeError, IndexError, AttributeError) as error:
            raise ValueError(f"Invalid compilation data: {error}") from error
    return export


def validate_invocation(directory, index, *, findings_for=None, summarize=None):
    """Read exactly the declared reports. Never follow stored absolute paths."""
    from .snapshot import snapshot

    invocation = check_index(directory, index)
    records, failures = {}, []
    for entry in index["reports"]:
        name = entry["analyzer"]
        folder, run = read_entry(invocation, entry)
        if run["outcome"] == "incomplete":
            failures.extend(check_incomplete(folder, name, run, entry["status"]))
            continue
        for file in ("policy.json", "sources.json", "findings.json.zst"):
            regular(folder / file)
        _, sources, findings, policy = snapshot(folder, name, run=run)
        if summarize is not None:
            findings = summarize(findings)
        elif len(index["reports"]) > 1 and name != findings_for:
            findings = None
        records[name] = run, sources, findings, policy
        if index["requested"] == "all" and run["selection"] != {"mode": "full"}:
            raise ValueError("Unexpected selectors in run all")
    if index["status"] != max(row["status"] for row in index["reports"]):
        raise ValueError("Invocation status and analyzer reports disagree")
    if failures:
        raise Rejection("incomplete", f"Incomplete {failures[0]['analyzer']} analysis: "
                        + failures[0]["message"], failures)
    return index, records, check_exports(directory, index, records)


def saved_report(directory, analyzer=None):
    from .archive import report_directory
    with report_directory(directory) as root:
        _, records, _ = read_invocation(root, findings_for=analyzer)
    if analyzer is None and len(records) == 1:
        return next(iter(records.values()))
    if analyzer not in records:
        raise ValueError("Select exactly one analyzer present in the invocation")
    return records[analyzer]
