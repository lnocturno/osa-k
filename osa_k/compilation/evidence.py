"""Reconcile saved compiler action partitions against the bound build."""

from pathlib import PurePosixPath
import re

from osa_k.integration.scope import Scope
from .manifest import target_digest
from .request import Compilation
from .selection import classification


def check_extent(run, sources, policy, profile, scope):
    selection = run["selection"]
    tool = run["analyzer"]
    if profile is not None:
        if (tool != "cppcheck" or selection.get("profile") != profile
                or profile not in policy["tool_setup"]["profiles"]):
            raise ValueError(f"Expected only Cppcheck profile {profile!r}")
        scope = policy["tool_setup"]["profiles"][profile]["target"]
    elif tool not in {"csa", "clang-tidy"} or selection.get("scope") != scope:
        raise ValueError(f"Expected only compilation scope {scope!r}")
    if (selection["mode"] != "full" or scope not in policy["project"]["targets"]
            or "compilation" not in sources or run["outcome"] == "skipped"):
        raise ValueError("Expected complete compilation evidence for the requested selection")
    rows = sources["compilation"]["inputs"]
    if (len(rows) != 1 or rows[0]["profile"] != profile or rows[0]["target"] != scope
            or not rows[0]["verified"] or not rows[0]["selected"]):
        raise ValueError("Expected positive coverage of exactly one verified profile or scope")


def check_export(export, run, sources, policy):
    targets = policy["project"]["targets"]
    labels = export["command_targets"]
    total = export["total_commands"]
    exported = export["scope"]
    inputs = sources["input_sha256"]
    key = sources["compilation"]["inputs"][0]["database"]
    allowed = set(run["compilation"]["targets"].values())
    if (exported != "all" and allowed != {exported} or exported != key or export["targets"] != targets
            or inputs.get(f"binding/{key}") != export["binding_sha256"]
            or inputs[f"database/{key}"] != export["sha256"]
            or inputs[f"command_targets/{key}"] != target_digest(labels)):
        raise ValueError("Report does not match the compilation export")
    producer = export["producer"]
    if (producer["config_sha256"] != policy["project"]["ops_sha256"]
            or producer["project"]["commit"] and producer["project"]["commit"] != run["commit"]["output"]):
        raise ValueError("Compilation producer and analysis checkout disagree")
    rules = policy["configured_policy"]
    root = PurePosixPath("/")
    recorded = Scope(root, rules, effective=policy["effective_excluded_directories"])
    roots = {item["name"]: [root / d for d in item["roots"]] for item in rules.get("profiles", [])}
    files = run["selection"].get("resolved_files", [])
    source = root / files[0] if files and files[0].endswith(".c") else None
    for row in sources["compilation"]["inputs"]:
        if (not row["verified"] or row["total"] != total or row["database"] != key
                or any(labels[i] != row["target"] for i in row["selected"] + row["excluded"])):
            raise ValueError("Command indices disagree with the compilation export")
        if "call_context" in row:
            from osa_k.analyzers.cppcheck.call_evidence import check_actions
            check_actions(row, rules, export)
        check_partition(row, export, recorded, roots.get(row["profile"]), source)


def check_partition(row, export, scope, directories, source):
    """Reconstruct the primary action groups independently of any call context."""
    expected = {"selected": [], "excluded": []}
    for index, name in enumerate(export["sources"]):
        if export["command_targets"][index] != row["target"]:
            continue
        field = classification(scope.root / name, scope, directories=directories, source=source)
        if field:
            expected[field].append(index)
    for field, names in (("selected", "sources"), ("excluded", "policy_excluded")):
        indices = expected[field]
        if indices != row[field] or sorted({export["sources"][i] for i in indices}) != row[names]:
            raise ValueError(f"Incomplete group of {field} compiler actions for {row['target']}")


def requested_targets(run, tool):
    request = Compilation.from_record(run["compilation"])
    hashes = ["database", "command_targets"]
    if request.manifest:
        hashes.append("binding")
    if tool != "cppcheck":
        target = run["selection"].get("scope", "all")
        if request.targets != {target: target}:
            raise ValueError("Inconsistent requested build target")
    return request, hashes


def check_target(run, policy, request, row):
    profile, target = row["profile"], row["target"]
    if run["analyzer"] == "cppcheck":
        build = policy["tool_setup"]["profiles"][profile]
        if (build["target"] != target
                or request.targets.get(profile) != target
                or run["selection"].get("profile", profile) != profile):
            raise ValueError("Profile and compilation target disagree")
        if build["source_inventory"] == "tracked" and (row["missing"] or row["other_targets"]):
            raise ValueError(f"{profile}: missing tracked compiler inputs")
    elif profile is not None or target != run["selection"].get("scope", target):
        raise ValueError("Unexpected compilation scope")


def check_indices(row, owners):
    key, target = row["database"], row["target"]
    for field in ("selected", "completed", "excluded"):
        indices = row[field]
        if (not isinstance(indices, list) or len(indices) != len(set(indices))
                or any(type(i) is not int or not 0 <= i < row["total"] for i in indices)):
            raise ValueError("Invalid compilation indices")
    for index in row["selected"] + row["excluded"]:
        if (key, index) in owners:
            raise ValueError("Multiple owners for one compiler action")
        owners[key, index] = target


def check_paths(row):
    classified = set()
    for field in ("sources", "policy_excluded", "other_targets", "missing"):
        paths = row[field]
        if paths != sorted(set(paths)) or any(not p or PurePosixPath(p).is_absolute()
                                              or ".." in PurePosixPath(p).parts for p in paths):
            raise ValueError("Invalid compilation paths")
        if not classified.isdisjoint(paths):
            raise ValueError("Conflicting compilation path classifications")
        classified.update(paths)
    if (set(row["selected"]) != set(row["completed"])
            or set(row["selected"]).intersection(row["excluded"])
            or len(row["sources"]) > len(row["selected"]) or bool(row["sources"]) != bool(row["selected"])
            or len(row["policy_excluded"]) > len(row["excluded"])
            or bool(row["policy_excluded"]) != bool(row["excluded"])):
        raise ValueError("Inconsistent compilation completion")


def check_compilation(run, sources, policy):
    """Reconcile finished compiler actions with their checked source inventory."""
    data = sources["compilation"]
    rows = data["inputs"]
    coverage = run["coverage"]
    tool = run["analyzer"]
    if tool not in {"cppcheck", "csa", "clang-tidy"} or not isinstance(rows, list) or not rows:
        raise ValueError("Invalid compilation inventory")
    seen, selected, excluded = set(), set(), set()
    sizes, owners = {}, {}
    targets = policy["project"].get("targets", {})
    digests = sources["input_sha256"]
    request, hashes = requested_targets(run, tool)
    for row in rows:
        profile, target, key = row["profile"], row["target"], row["database"]
        check_target(run, policy, request, row)
        if (row["verified"] is not bool(request.manifest)
                or (profile, target) in seen or target not in (targets or {None}) or key not in ("all", target)
                or type(row["verified"]) is not bool or type(row["total"]) is not int or row["total"] < 1
                or any(not re.fullmatch("[0-9a-f]{64}", digests[f"{name}/{key}"])
                       for name in hashes)):
            raise ValueError("Invalid compilation binding")
        seen.add((profile, target))
        if sizes.setdefault(key, row["total"]) != row["total"]:
            raise ValueError("Inconsistent compilation database size")
        check_indices(row, owners)
        check_paths(row)
        selected.update(row["sources"])
        excluded.update(row["policy_excluded"])
    if tool == "cppcheck" and request.targets != dict(seen):
        raise ValueError("Missing selected Cppcheck profile")
    if tool != "cppcheck" and request.targets == {"all": "all"} and targets:
        if {row["target"] for row in rows if row["selected"]} != set(targets):
            raise ValueError("Missing build target in full compilation inventory")
    omitted = [p for key in ("inactive", "unobserved", "other_targets", "policy_excluded") for p in data[key]]
    if (sorted(omitted) != sources["excluded"] or sorted(excluded) != data["policy_excluded"]
            or sorted(selected) != sources["selected"] or sources["completed"] != sources["selected"]
            or any(sum(len(row[k]) for row in rows) != coverage[k] for k in ("selected", "completed", "excluded"))):
        raise ValueError("Compilation inventory and coverage disagree")
