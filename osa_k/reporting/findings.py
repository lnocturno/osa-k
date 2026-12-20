"""Portable diagnostic occurrences and their links to policy declarations."""

from collections import Counter
import hashlib
import json

from osa_k import SCHEMA_VERSION


def project_path(root, filename):
    """External locations stay in native evidence and never masquerade as project paths."""
    if not filename:
        return None
    path = root / filename
    if not path.is_relative_to(root) or ".." in path.parts:
        return None
    return path.relative_to(root).as_posix()


def fingerprint(row):
    # Exclude project roots, line numbers and policy decisions. Repeated rows
    # retain their multiplicity when code moves or a suppression changes.
    identity = [row[key] for key in ("analyzer", "severity", "rule", "file", "message", "context")]
    if action := row.get("action"):
        identity.extend(action.get(key) for key in ("target", "profile", "source"))
    if row.get("external_file"):
        identity.append(row["external_file"])
    return hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()


def counts(rows):
    by_severity = Counter()
    suppressed = 0
    for row in rows:
        by_severity[row["severity"]] += 1
        suppressed += row["suppressed"]
    total = by_severity.total()
    return {"total": total, "active": total - suppressed, "suppressed": suppressed,
            "by_severity": dict(by_severity)}


class Findings:
    def __init__(self, analyzer):
        self.analyzer = analyzer
        self.rows = []
        self.declarations = {}

    def declare(self, key, entry):
        if key in self.declarations and self.declarations[key] != entry:
            raise ValueError(f"Conflicting declarations for {key}")
        self.declarations[key] = entry
        return key

    def source(self, entry, revision=None):
        key = f"source/{revision or 'current'}/{entry['file']}:{entry['comment_line']}"
        return self.declare(key, dict(entry, revision=revision))

    def source_declarations(self):
        """Use only the markers read from the analyzed sources, keeping their revisions."""
        return [dict(entry, selected_by_policy=True)
                for key, entry in self.declarations.items() if key.startswith("source/")]

    @staticmethod
    def location(root, filename):
        name = project_path(root, filename)
        if name is None and filename:
            return dict(file=None, external_file=str(filename))
        return dict(file=name)

    def add(self, *, severity, rule, file, line, message, context=(), matches=(), revision=None, **details):
        row = dict(analyzer=self.analyzer, severity=severity, rule=rule, file=file, line=line,
                   message=message, context=list(context), revision=revision, suppressed=bool(matches),
                   matches=list(matches), reason=self.declarations[matches[0]]["reason"] if matches else None,
                   **details)
        self.rows.append(row)
        return row

    def record(self, result):
        for row in self.rows:
            row["fingerprint"] = fingerprint(row)
            for item in row.get("occurrences", []):
                item["fingerprint"] = fingerprint(dict(row, **item))
        summary = counts(self.rows)
        if summary["active"] != result.findings:
            raise ValueError(f"{self.analyzer}: active findings disagree with assessment")
        data = {"schema_version": SCHEMA_VERSION, "analyzer": self.analyzer, "counts": summary,
                "declarations": self.declarations, "findings": self.rows}
        if self.analyzer == "clang-tidy":
            data["native_counts"] = counts(occurrences(self.rows))
        return data


def occurrences(rows):
    """Expand one action at a time, keeping group context available to each consumer."""
    for row in rows:
        if "occurrences" not in row:
            yield row
            continue
        for item in row["occurrences"]:
            yield dict(row, **item)
