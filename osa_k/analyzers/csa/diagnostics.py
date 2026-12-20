"""Read and classify CSA diagnostics."""

import plistlib
import re
from collections import Counter
from pathlib import Path

from .exceptions import active_calls, matching_exceptions

DIAGNOSTIC = re.compile(r"^.*?:\d+:\d+: warning: (.*?) \[([^\]]+)\]$", re.MULTILINE)


def findings(plist, log, directory):
    """Validate both output channels so a dropped path report cannot look clean."""
    data = plistlib.loads(plist.read_bytes())
    if (
        not isinstance(data.get("diagnostics"), list)
        or not isinstance(data.get("files"), list)
        or not data.get("clang_version")
    ):
        raise ValueError("Incomplete Clang plist")
    result = []
    for diagnostic in data["diagnostics"]:
        location = diagnostic["location"]
        filename = data["files"][location["file"]]
        if location["line"] < 1 or location["col"] < 1:
            raise ValueError("Invalid diagnostic location")
        result.append(
            {
                "file": str((directory / filename).resolve()),
                "line": location["line"],
                "column": location["col"],
                "checker": diagnostic["check_name"],
                "message": diagnostic["description"],
                "calls": active_calls(diagnostic, data["files"], directory),
            }
        )
    raw = DIAGNOSTIC.findall(log)
    if Counter(raw) != Counter((row["message"], row["checker"]) for row in result):
        raise ValueError("Native diagnostics and plist disagree; analysis report is incomplete")
    # Frontend and output failures are not source findings, even on exit zero.
    remaining = DIAGNOSTIC.sub("", log)
    if re.search(
        r"^(?:clang(?:-\d+)?: |\S.*?:\d+(?::\d+)?: )?"
        r"(?:fatal error|error|warning):|^LLVM ERROR|^PLEASE submit a bug report",
        remaining,
        re.IGNORECASE | re.MULTILINE,
    ):
        raise ValueError("Clang frontend/tool diagnostic; inspect the input log")
    return result


def classify(records, policy, entries, root):
    rule = next(
        (rule for rule in policy["external_diagnostics"] if rule["origin"] == "kernel"), None
    )
    for record in records:
        kernel = [Path(tree) for tree in record["kernel_roots"]]
        for row in record["findings"]:
            row["disposition"] = "active"
            if rule and any(Path(row["file"]).is_relative_to(tree) for tree in kernel):
                row.update(disposition="kernel", reason=rule["reason"])
            elif matches := matching_exceptions(entries, row, root):
                row.update(disposition="suppressed", exception=matches[0], matches=matches,
                           reason=matches[0]["reason"])
