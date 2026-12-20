"""Render saved findings without changing the analyzer's verdict or evidence."""

from collections import Counter
import json

from osa_k import SCHEMA_VERSION
from .invocation import saved_report


def diagnostic_location(row):
    return {key: row.get(key) for key in ("file", "external_file", "line", "column", "severity",
                                          "rule", "message", "context")}


def location_key(location, index):
    # An unidentified location is insufficient to merge whole-program diagnostics.
    if (location["file"] or location["external_file"]) and location["line"]:
        return json.dumps(location, sort_keys=True)
    return index


def diagnostic_summary(evidence, limit):
    """Count every occurrence, retaining at most limit active locations."""
    counts = evidence.get("native_counts", evidence["counts"])
    examples = {}
    grouped = evidence["analyzer"] == "cppcheck"
    for index, row in enumerate(evidence["findings"]):
        if not limit or not counts["active"]:
            break
        if row["suppressed"]:
            continue
        location = diagnostic_location(row)
        key = location_key(location, index) if grouped else index
        if key in examples:
            examples[key]["active_occurrences"] += 1
        elif len(examples) < limit:
            del location["context"]
            hits = sum(not hit["suppressed"] for hit in row["occurrences"]) if "occurrences" in row else 1
            examples[key] = dict(location, active_occurrences=hits)
        if not grouped and len(examples) == limit:
            break
    return dict(occurrences={key: counts[key] for key in ("total", "active", "suppressed")},
                examples=list(examples.values()))


def group_cppcheck(evidence):
    """Match locations within a run. Cross-run fingerprints deliberately omit lines."""
    groups = {}
    for index, row in enumerate(evidence["findings"]):
        action = row.get("action")
        if (not isinstance(action, dict) or not all(isinstance(action.get(key), str) and action[key]
                                                     for key in ("profile", "target"))
                or type(action.get("batch")) is not int or action["batch"] < 1 or "line" not in row):
            raise ValueError(f"Missing Cppcheck evidence for occurrence {index}")
        location = diagnostic_location(row)
        key = location_key(location, index)
        group = groups.setdefault(key, dict(location, active=0, suppressed=0, occurrences=[]))
        group["suppressed" if row["suppressed"] else "active"] += 1
        group["occurrences"].append(dict(index=index, action=action, suppressed=row["suppressed"],
                                         matches=row["matches"], reason=row["reason"]))
    active = sum(item["active"] > 0 for item in groups.values())
    return dict(schema_version=SCHEMA_VERSION, analyzer="cppcheck", counts=evidence["counts"],
                group_counts=dict(total=len(groups), active=active, suppressed=len(groups) - active),
                declarations=evidence["declarations"], groups=list(groups.values()))


def render(data):
    counts = data["counts"]
    label = "Diagnostics" if "native_counts" in data else "Occurrences"
    lines = [f"{label}: {counts['total']} ({counts['active']} active, {counts['suppressed']} suppressed)"]
    if "native_counts" in data:
        lines.append(f"Native occurrences: {data['native_counts']['total']}")
    if "groups" in data:
        groups = data["group_counts"]
        lines.append(f"Unique groups: {groups['total']} ({groups['active']} active, {groups['suppressed']} suppressed)")
    for row in data["groups"] if "groups" in data else data["findings"]:
        path = row["file"] or row.get("external_file") or "<unknown>"
        position = "".join(f":{row[key]}" for key in ("line", "column") if row.get(key) is not None)
        lines.extend(["", f"{path}{position}: {row['severity']} [{row['rule']}] {row['message']}"])
        lines.extend(f"  {note}" for note in row["context"])
        if "groups" in data:
            items = row["occurrences"]
            profiles = Counter(item["action"]["profile"] for item in items)
            lines.append(f"  Occurrences: {len(items)} ({row['active']} active, {row['suppressed']} suppressed)")
            lines.append("  Profiles: " + ", ".join(f"{key} ({count})" for key, count in profiles.items()))
        elif row["suppressed"]:
            lines.append(f"  Suppressed: {row['reason']}")
    return "\n".join(lines)


def show(args):
    run, _, data, _ = saved_report(args.run, args.analyzer)
    if args.grouped:
        if run["analyzer"] != "cppcheck":
            raise ValueError("--grouped requires a Cppcheck report")
        data = group_cppcheck(data)
    print(json.dumps(data, indent=2) if args.format == "json" else render(data))
    return 0
