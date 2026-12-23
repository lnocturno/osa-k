"""Audit captured declarations. Never apply the current checkout to an older run."""

from collections import Counter, defaultdict
from itertools import combinations
from pathlib import PurePosixPath

from osa_k import SCHEMA_VERSION
from osa_k.analyzers import checkpatch
from .findings import occurrences
from .metadata import clean_worktree
from .snapshot import full_scan
from .invocation import saved_report


def component(name):
    if not name:
        return "(no location)"
    parts = PurePosixPath(name).parts
    return parts[0] if len(parts) > 1 else "(root)"


def distribution(entries, rows, key):
    groups = defaultdict(lambda: {"declarations": 0, "active": 0, "suppressed": 0})
    for item in entries:
        groups[key(item)]["declarations"] += 1
    for row in rows:
        groups[key(row)]["suppressed" if row["suppressed"] else "active"] += 1
    return dict(sorted(groups.items()))


def overlaps(declarations, rows):
    ranges = defaultdict(list)
    for key, entry in declarations.items():
        if "comment_line" in entry:
            ranges[entry["revision"], entry["file"], entry["rule"]].append(key)
    shared = Counter(pair for row in rows for pair in combinations(sorted(row["matches"]), 2))
    pairs = set(shared)
    for keys in ranges.values():
        for left, right in combinations(sorted(keys), 2):
            a, b = declarations[left], declarations[right]
            if max(a["line"], b["line"]) <= min(a["end_line"], b["end_line"]):
                pairs.add((left, right))
    return [{"ids": list(pair), "shared_hits": shared[pair]} for pair in sorted(pairs)]


def assess(entry, hits, applied, full, disabled, analyzer):
    if applied:
        return "applied"
    if hits:
        return "shadowed"
    if not entry.get("selected_by_policy", True):
        return "excluded"
    if full and analyzer == "clang-tidy" and entry.get("eligible_actions"):
        return "unused_candidate"
    if analyzer != "checkpatch" or not full:
        return "partial"
    if entry["rule"] in disabled:
        return "disabled"
    if entry["rule"] == "CAMELCASE":
        return "deduplication_possible"
    return "unused_candidate"


def compare(current, previous):
    run, sources, evidence, policy = current
    old, inputs, baseline, settings = previous
    if run["project"] != old["project"]:
        raise ValueError("Cannot compare runs of different projects")

    def identities(data, suppressed):
        return Counter(row["fingerprint"] for row in occurrences(data["findings"])
                       if row["suppressed"] == suppressed)

    changes = []
    for state, suppressed in (("active", False), ("suppressed", True)):
        before, after = identities(baseline, suppressed), identities(evidence, suppressed)
        for key in sorted(before.keys() | after.keys()):
            if before[key] != after[key]:
                changes.append({"state": state, "fingerprint": key,
                                "before": before[key], "after": after[key]})
    differences = []
    for key, a, b in (
        ("selection", run["selection"], old["selection"]),
        ("inputs", sources.get("input_sha256"), inputs.get("input_sha256")),
        ("patches", sources.get("patches"), inputs.get("patches")),
        ("paths", sources["selected"], inputs["selected"]),
        ("configuration", run["configuration"], old["configuration"]),
        ("policy", policy["configured_policy"], settings["configured_policy"]),
        ("settings", policy["tool_setup"], settings["tool_setup"]),
        ("models", policy["native_files_sha256"], settings["native_files_sha256"]),
        ("registration", policy["project"], settings["project"]),
        ("build", run["project_info"]["metadata"], old["project_info"]["metadata"]),
        ("scope_environment", policy["scope_environment"], settings["scope_environment"]),
        ("project_revision", run["commit"]["output"], old["commit"]["output"]),
        ("tool", run["tool"].get("sha256"), old["tool"].get("sha256")),
        ("environment_tools", run.get("environment_tools"), old.get("environment_tools")),
        ("tool_data", run["tool"].get("data_sha256"), old["tool"].get("data_sha256")),
        ("osa_k", run["osa_k"].get("output"), old["osa_k"].get("output")),
    ):
        if a != b:
            differences.append(key)
    native = evidence.get("native_counts", evidence["counts"])
    prior = baseline.get("native_counts", baseline["counts"])
    return {
        "native_delta": {k: native[k] - prior[k] for k in ("active", "suppressed", "total")},
        "previous": baseline["counts"],
        "delta": {k: evidence["counts"][k] - baseline["counts"][k]
                  for k in ("active", "suppressed", "total")},
        "differences": differences, "changes": changes,
    }


def checkpatch_gaps(run):
    gaps = []
    assets = {*checkpatch.SCRIPT_DATA, PurePosixPath(checkpatch.DOCUMENTATION).name}
    if not assets <= run["tool"].get("data_sha256", {}).keys():
        gaps.append("tool_data")
    for name in ("perl", "git"):
        if run.get("environment_tools", {}).get(name, {}).get("status") != 0:
            gaps.append(f"{name}_version")
    return gaps


def environment_gaps(run):
    gaps = []
    for key in ("commit", "osa_k"):
        if run[key].get("status") != 0 or not run[key].get("output"):
            gaps.append(f"{key}_revision")
    for key in ("project_info", "osa_k"):
        if not clean_worktree(run[key].get("worktree")):
            gaps.append(f"{key}_worktree")
    if not run.get("config_in_project"):
        gaps.append("external_config")
    if not run["tool"].get("sha256"):
        gaps.append("tool_digest")
    if run["analyzer"] == "checkpatch":
        gaps.extend(checkpatch_gaps(run))
    return gaps


def selection_gaps(run, sources):
    gaps = []
    selection = run["selection"]
    if selection["mode"] == "stdin":
        gaps.append("stdin_bytes")
    if selection["mode"] in {"diff", "commits"} and not selection.get("base"):
        gaps.append("base_revision")
    if selection["mode"] == "files":
        gaps.append("explicit_file_contents")
    if run["outcome"] == "skipped":
        gaps.append("skipped")
    if (run["coverage"] and run["coverage"]["unit"] == "patch"
            and len(sources.get("patches", [])) != run["coverage"]["completed"]):
        gaps.append("patch_digests")
    return gaps


def reproducibility(run, sources):
    """Report absent evidence, without assuming that recorded assets remain available."""
    gaps = environment_gaps(run)
    selection = run["selection"]
    if run["analyzer"] == "checkpatch" and selection["mode"] == "full":
        if any(f"source/{path}" not in sources.get("input_sha256", {}) for path in sources["selected"]):
            gaps.append("source_digests")
    if run["analyzer"] in {"csa", "clang-tidy", "cppcheck"}:
        gaps.append("external_headers")
        if not any(key.startswith("database/") for key in sources.get("input_sha256", {})):
            gaps.append("compilation_database")
    if run["analyzer"] in {"sparse", "smatch"}:
        gaps.append("kernel_tree")
    gaps.extend(selection_gaps(run, sources))
    return {"gaps": gaps, "project_revision": run["commit"]["output"],
            "kit_revision": run["osa_k"]["output"], "tool_sha256": run["tool"].get("sha256")}


def native_declarations(analyzer, policy):
    if analyzer not in {"clang-tidy", "cppcheck"}:
        return []
    declarations = [dict(entry, state="unobservable", matches=None, applied=None)
                    for entry in policy["inline_exceptions"]]
    return declarations


def audit(analyzer, directory, baseline=None):
    return audit_snapshot(saved_report(directory, analyzer), baseline)


def audit_snapshot(current, baseline=None):
    run, sources, evidence, policy = current
    analyzer = run["analyzer"]
    rows = evidence["findings"]
    entries = evidence["declarations"]
    mode = run["selection"]["mode"]
    full = full_scan(run, sources, policy)
    disabled = [item["id"] for item in policy["configured_policy"].get("disabled_checks", [])]
    hits, applied = Counter(), Counter()
    for row in occurrences(rows):
        hits.update(row["matches"])
        if row["suppressed"]:
            applied[row["matches"][0]] += 1
    decisions = []
    for key, item in entries.items():
        state = assess(item, hits[key], applied[key], full, disabled, analyzer)
        decisions.append(dict(item, id=key, matches=hits[key], applied=applied[key], state=state))
    report = {
        "schema_version": SCHEMA_VERSION, "analyzer": analyzer, "project": run["project"],
        "native_declarations": native_declarations(analyzer, policy),
        "native_counts": evidence.get("native_counts", evidence["counts"]),
        "mode": mode, "full": full, "counts": evidence["counts"],
        "disabled_rules": disabled, "declarations": decisions,
        "reproduction": reproducibility(run, sources),
        "states": dict(Counter(item["state"] for item in decisions)),
        "overlaps": overlaps(entries, occurrences(rows)),
        "file_exceptions": [k for k, item in entries.items() if item["scope"] == "file"],
        "by_rule": distribution(entries.values(), rows, lambda r: r["rule"] or "(untyped)"),
        "by_component": distribution(entries.values(), rows, lambda r: component(r.get("file"))
                                     if r.get("scope") not in {"layout", "policy", "advisory"} else "(policy)"),
    }
    if "coccinelle" in sources:
        report["coccinelle"] = sources["coccinelle"]
    if baseline:
        previous = saved_report(baseline, analyzer)
        comparison = report["comparison"] = compare(current, previous)
        if "coccinelle" in sources and "coccinelle" in previous[1]:
            from osa_k.analyzers.coccicheck.limits import compare_limits
            changes = compare_limits(previous[1]["coccinelle"]["coverage_limits"],
                                     sources["coccinelle"]["coverage_limits"])
            changes["comparable"] = (full and full_scan(previous[0], previous[1], previous[3])
                                     and not set(comparison["differences"]) - {"project_revision"})
            comparison["coverage_limits"] = changes
            before = {item["rule"] for item in previous[1]["coccinelle"]["skipped_rules"]}
            after = {item["rule"] for item in sources["coccinelle"]["skipped_rules"]}
            comparison["skipped_rules"] = dict(added=sorted(after - before), removed=sorted(before - after))
    return report


def declaration_lines(report):
    lines = []
    for item in report["declarations"]:
        lines.append(f"  {item['id']} [{item['rule']}, {item['scope']}] {item['state']} "
                     f"matches={item['matches']} applied={item['applied']}  {item['reason']}")
    for pair in report["overlaps"]:
        lines.append(f"Overlap: {' and '.join(pair['ids'])} ({pair['shared_hits']} shared hits)")
    for field in ("by_rule", "by_component"):
        for name, group in report[field].items():
            lines.append(f"  {name}: {group['declarations']} declarations, "
                         f"{group['active']} active, {group['suppressed']} suppressed")
    return lines


def comparison_lines(comparison):
    lines = []
    delta = comparison["delta"]
    lines.append(f"Change: {delta['active']:+d} active, {delta['suppressed']:+d} suppressed")
    native = comparison["native_delta"]
    if native != delta:
        lines.append(f"Native change: {native['active']:+d} active, {native['suppressed']:+d} suppressed")
    if limits := comparison.get("coverage_limits"):
        if not limits["comparable"]:
            lines.append("Partial checks or different inputs. Compare observed limits only.")
        lines.append(f"Macro limits: {len(limits['added'])} new, {len(limits['removed'])} no longer seen, "
                     f"{len(limits['changed'])} with changed rule counts")
        for row in limits["added"]:
            lines.append(f"  New: {row['file']}:{row['line']} [{row['name']}] {row['message']}")
    if skipped := comparison.get("skipped_rules"):
        lines.extend(f"Skipped rules {change}: " + ", ".join(names)
                     for change, names in skipped.items() if names)
    if comparison["differences"]:
        lines.append("Different inputs: " + ", ".join(comparison["differences"]))
    return lines


def render(report):
    counts = report["counts"]
    lines = [
        f"{report['analyzer']} audit for {report['project']} ({report['mode']})",
        f"Diagnostics: {counts['active']} active, {counts['suppressed']} suppressed",
        f"Declarations: {len(report['declarations'])}, file-wide: {len(report['file_exceptions'])}, "
        f"overlaps: {len(report['overlaps'])}",
    ]
    if "coccinelle" in report:
        lines.extend(f"Skipped rule: {item['rule']} ({item['reason']})"
                     for item in report["coccinelle"]["skipped_rules"])
        limits = report["coccinelle"]["coverage_limits"]
        lines.append(f"Macro coverage limits: {len(limits)} groups, "
                     f"{sum(row['occurrences'] for row in limits)} occurrences")
    if report["native_declarations"]:
        lines.append(f"Native declarations: {len(report['native_declarations'])} (hit counts unavailable)")
    if counts != report["native_counts"]:
        lines.append(f"Native occurrences before grouping: {report['native_counts']['total']}")
    if gaps := report["reproduction"]["gaps"]:
        lines.append("Reproduction gaps: " + ", ".join(gaps))
    if not report["full"]:
        lines.append("Partial observation. Unmatched declarations cannot establish disuse.")
    if "deduplication_possible" in report["states"]:
        lines.append("Checkpatch can report a CamelCase identifier only once across files.")
    if report["states"]:
        lines.append("States: " + ", ".join(f"{k}={v}" for k, v in sorted(report["states"].items())))
    lines.extend(declaration_lines(report))
    if comparison := report.get("comparison"):
        lines.extend(comparison_lines(comparison))
    return "\n".join(lines)
