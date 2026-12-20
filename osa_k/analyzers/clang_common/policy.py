"""Validate policy fields common to the Clang drivers."""

from pathlib import Path

from osa_k.policy.schema import validate_paths

ORIGINS = ("kernel", "excluded_headers")


def validate_origins(path, policy):
    for item in policy["anchors"]:
        validate_paths(path, [item["file"]])
        if (item["origin"] not in {"project", "kernel"} or item["file"] == "."
                or item["rule"].startswith("clang-diagnostic-") or not item["source"]
                or any(line != line.strip() or "\n" in line for line in item["source"])):
            raise ValueError(f"{path}: expected an exact diagnostic and trimmed source excerpt")
    origins = [rule["origin"] for rule in policy["external_diagnostics"]]
    if len(set(origins)) != len(origins) or set(origins) - set(ORIGINS):
        raise ValueError(f"{path}: external diagnostic origins must be unique and known")


def classify_headers(ctx, records):
    rule = next((r for r in ctx.rules["external_diagnostics"] if r["origin"] == "excluded_headers"), None)
    if rule:
        for record in records:
            for row in record["findings"]:
                exclude_header(ctx, rule, row)


def exclude_header(ctx, rule, row):
    """Only explicit project exclusions can cover a primary header warning."""
    if row["disposition"] != "active" or row["checker"].startswith("clang-diagnostic-"):
        return
    path = Path(row["file"]).resolve()
    if path.suffix != ".h" or not path.is_relative_to(ctx.root):
        return
    if reason := ctx.scope.exclusion(path, declared_only=True):
        row.update(disposition="excluded_headers", reason=reason,
                   exception=dict(rule, file=path.relative_to(ctx.root).as_posix(),
                                  policy_reason=rule["reason"], reason=reason))


ANCHORS = [{"origin": str, "file": str, "rule": str, "message": str, "source": [str], "reason": str}]


def anchored(item, row, roots, read=Path.read_bytes):
    if item["rule"] != row["checker"] or item["message"] != row["message"]:
        return False
    path = Path(row["file"])
    if not any(path == root / item["file"] for root in roots) or not path.is_file():
        return False
    # Clang offsets count LF bytes. Form feeds and lone CR are not new lines.
    lines = [line.decode(errors="surrogateescape").strip() for line in read(path).split(b"\n")]
    excerpt = item["source"]
    ends = [i + len(excerpt) for i, line in enumerate(lines)
            if line == excerpt[0] and lines[i:i + len(excerpt)] == excerpt]
    return ends == [row["line"]]


def classify_anchors(ctx, records, *, read=Path.read_bytes):
    anchors = ctx.rules["anchors"]
    for index, item in enumerate(anchors):
        ctx.findings.declare(f"anchors/{index}", dict(item, scope="anchor"))
    for record in records:
        for row in record["findings"]:
            if row["disposition"] != "active":
                continue
            for index, item in enumerate(anchors):
                roots = [ctx.root] if item["origin"] == "project" else map(Path, record["kernel_roots"])
                if anchored(item, row, roots, read):
                    row.update(disposition="anchor", reason=item["reason"], exception=item,
                               policy_matches=[f"anchors/{index}"])
                    break
