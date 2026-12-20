"""Retain the compiler action and policy decision of each Clang diagnostic."""

from osa_k.reporting.findings import project_path


def diagnostic_key(row):
    return row["file"], row["offset"], row["checker"], row["message"]


def unique_findings(raw):
    unique = {}
    for row in raw:
        key = diagnostic_key(row)
        # One active header occurrence takes precedence over compatibility matches.
        if key not in unique or row.get("disposition", "active") == "active":
            unique[key] = row
    return unique


def matches(ctx, row):
    disposition = row["disposition"]
    if disposition == "active":
        return []
    if disposition == "suppressed":
        return [ctx.findings.source(entry) for entry in row["matches"]]
    keys = list(row.get("policy_matches", ()))
    if disposition == "excluded_headers":
        item = row["exception"]
        key = f"external_diagnostics/excluded_headers/{row['checker']}/{item['file']}"
        keys.insert(0, ctx.findings.declare(key, dict(item, scope="policy", rule=row["checker"])))
    if disposition == "kernel":
        rule = next(r for r in ctx.rules["external_diagnostics"] if r["origin"] == "kernel")
        key = f"external_diagnostics/kernel/{row['checker']}"
        keys.insert(0, ctx.findings.declare(key, dict(rule, scope="policy", rule=row["checker"])))
    return keys


def occurrence(ctx, record, row):
    keys = matches(ctx, row)
    action = dict(source=project_path(ctx.root, record["file"]),
                  command_index=record["command_index"], target=record["target"], kind=record["kind"])
    notes = []
    for location in row.get("notes", row.get("calls", [])):
        notes.append(dict(location, **ctx.findings.location(ctx.root, location["file"])))
    return dict(action=action, notes=notes, matches=keys, suppressed=bool(keys),
                reason=row.get("reason") if keys else None)


def capture(ctx, records, *, grouped=False):
    """Match the public verdict unit while retaining all per-action observations."""
    groups = {}
    for record in records:
        for row in record["findings"]:
            key = diagnostic_key(row) if grouped else len(groups)
            groups.setdefault(key, []).append((row, occurrence(ctx, record, row)))
    for group in groups.values():
        # Use the same representative as the text report.
        if grouped:
            chosen, = unique_findings(row for row, _ in group).values()
            native = next(item for row, item in group if row is chosen)
            details = {"occurrences": [item for _, item in group]}
        else:
            (chosen, native), = group
            details = {"action": native["action"], "calls": native["notes"]}
        ctx.findings.add(**ctx.findings.location(ctx.root, chosen["file"]),
                         severity="warning", rule=chosen["checker"], line=chosen["line"],
                         column=chosen["column"], message=chosen["message"],
                         matches=native["matches"], **details)
