"""Persistent evidence for individual Kbuild checker invocations."""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from osa_k.runtime.files import write_record


def capture(directory, tool, binary, arguments, source, *, reason=None, echo=False):
    """Publish intent before spawn and stream output even if the checker is killed."""
    directory = Path(directory)
    with tempfile.NamedTemporaryFile(dir=directory, prefix="check-", suffix=".json",
                                     delete=False) as handle:
        path = Path(handle.name)
    log = path.with_suffix(".log")
    command = [binary, *arguments]
    record = {"tool": tool, "directory": str(Path.cwd()),
              "file": str(source), "arguments": command,
              "state": "started", "returncode": None,
              "skipped": "policy exclusion" if reason else None, "reason": reason}
    write_record(path, record)
    with log.open("wb") as output:
        status = 0 if reason else subprocess.run(
            command, stdout=output, stderr=subprocess.STDOUT).returncode
    record.update(state="complete", returncode=status)
    write_record(path, record)
    if echo:
        # checker-valid.sh examines stdout as well as the native exit status.
        with log.open("rb") as stream:
            while data := stream.read(65536):
                os.write(1, data)
    return status if status >= 0 else 128 - status


# Only a complete position can end the path. Do not retry inside a diagnostic
# message when its severity is unrecognized (e.g. a note quoting an error).
POSITION = (r"(?>(?P<file>.+?):(?P<line>\d+)(?::(?P<column>\d+))?"
            r"(?=:(?:\s|$)|,?$| \S+\(\)))")
# A bare or tool-prefixed severity owns the rest of the line, including
# any quoted positions. A bracketed label must end before a delimiter so
# that warning[1].h is still parsed as a path.
DIAGNOSTIC = re.compile(
    rf"^(?:[^:\s]+:\s*|{POSITION}(?::| (?P<function>\S+\(\)))\s+)??"
    r"(?P<severity>(?:fatal )?error|warn(?:ing)?)(?=(?:\[[^\]\n]+\])?(?:[:\s]|$))",
    re.IGNORECASE,
)


def diagnostic_kind(match, tool):
    if not match:
        return None
    severity = match["severity"].lower()
    # A diagnostic cap means the remainder of this input has not been analyzed.
    if re.search(r"\btoo many (?:warnings|errors)\b", match.string[match.end():], re.IGNORECASE):
        return "frontend"
    if "error" in severity and not (tool == "smatch" and match["function"]):
        return "frontend"
    return "finding"


def read_records(directory, tool, binary):
    records, failures = [], []
    for path in sorted(Path(directory).glob("*.json")):
        try:
            row = json.loads(path.read_text())
            if (row["tool"] != tool or not Path(row["file"]).is_absolute()
                    or not Path(row["directory"]).is_absolute()
                    or not isinstance(row["arguments"], list) or not row["arguments"]
                    or row["arguments"][0] != binary
                    or row["state"] not in {"started", "complete"}
                    or row["skipped"] not in {None, "policy exclusion"}
                    or (row["skipped"] and not isinstance(row.get("reason"), str))):
                raise ValueError("invalid invocation metadata")
            records.append(row)
            row["log"] = path.with_suffix(".log")
            if (row["state"] != "complete" or type(row["returncode"]) is not int
                    or not row["log"].is_file()):
                failures.append(f"Unfinished checker record: {path}")
            elif row["returncode"]:
                failures.append(f"Checker exit status {row['returncode']}: {row['file']}")
        except (OSError, ValueError, KeyError, TypeError) as error:
            failures.append(f"Invalid checker record {path}: {error}")
    return records, failures
