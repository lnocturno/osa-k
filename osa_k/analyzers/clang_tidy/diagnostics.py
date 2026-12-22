"""Read and classify clang-tidy diagnostics."""

import functools
import re
from collections import Counter
from pathlib import Path

from osa_k.compilation.command import argument_groups
from osa_k.reporting.findings import project_path

from .policy import ASSIGNMENT

DIAGNOSTIC = re.compile(
    r"^.+?:\d+:\d+: (warning|error|fatal error): (.*?) \[([^\]]+)\]$", re.MULTILINE
)


@functools.lru_cache(maxsize=1024)
def source_bytes(filename):
    return Path(filename).read_bytes()


def location(message, directory):
    filename = message["FilePath"]
    offset = message["FileOffset"]
    if not filename or not isinstance(offset, int) or offset < 0:
        raise ValueError("Invalid clang-tidy diagnostic location")
    path = (directory / filename).resolve()
    source = source_bytes(str(path))
    if offset > len(source):
        raise ValueError(f"Diagnostic offset exceeds source size: {path}")
    return {
        "file": str(path),
        "offset": offset,
        "line": source.count(b"\n", 0, offset) + 1,
        "column": offset - source.rfind(b"\n", 0, offset),
        "message": message["Message"],
    }


def note_location(note, directory):
    if not isinstance(note, dict) or not isinstance(note.get("Message"), str):
        raise ValueError("Invalid clang-tidy note message")
    if note.get("FilePath"):
        return location(note, directory)
    return dict(message=note["Message"], file=None, offset=None, line=None, column=None)


def findings(path, log, entry):
    import yaml

    # Native clang-tidy does not create an export when there are no diagnostics.
    # Completion is independently proven by its per-input check profile below.
    try:
        data = (
            yaml.load(path.read_bytes(), Loader=yaml.CSafeLoader)
            if path.is_file()
            else {"MainSourceFile": entry["file"], "Diagnostics": []}
        )
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid YAML diagnostic export: {error}") from error
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("Diagnostics"), list)
        or not isinstance(source := data.get("MainSourceFile"), str)
        or Path(source).resolve() != Path(entry["file"])
    ):
        raise ValueError("Missing or invalid clang-tidy diagnostic export")
    result = []
    for row in data["Diagnostics"]:
        if row["Level"] != "Warning" or row["DiagnosticName"] == "clang-diagnostic-error":
            raise ValueError("Frontend/tool error in clang-tidy export; see native log")
        directory = Path(entry["directory"])
        if Path(row["BuildDirectory"]).resolve() != directory:
            raise ValueError("Diagnostic build directory differs from the selected command")
        result.append(
            dict(
                location(row["DiagnosticMessage"], directory),
                checker=row["DiagnosticName"],
                level=row["Level"],
                notes=[note_location(note, directory) for note in row.get("Notes", [])],
            )
        )
    raw = DIAGNOSTIC.findall(log)
    if Counter(raw) != Counter(("warning", row["message"], row["checker"]) for row in result):
        raise ValueError("Native diagnostics and YAML disagree; analysis is incomplete")
    remaining = DIAGNOSTIC.sub("", log)
    if re.search(
        r"^(?:.*?: )?(?:fatal error|error|warning):|^LLVM ERROR|"
        r"^PLEASE submit a bug report|^Error while processing",
        remaining,
        re.IGNORECASE | re.MULTILINE,
    ):
        raise ValueError("Unclassified frontend/tool diagnostic; see native log")
    return result


def warning_flags(record):
    """Keep explicit warning controls that survive later direct overrides."""
    flags = set()
    for arg, *_ in argument_groups(record["original"], record["file"]):
        if not arg.startswith("-W"):
            continue
        if arg.startswith("-Wno-"):
            flags.discard("-W" + arg[5:])
            flags.discard("-Werror=" + arg[5:])
        else:
            flags.discard("-Wno-" + arg[2:])
            if arg.startswith("-Werror="):
                flags.discard("-Wno-" + arg[8:])
        flags.add(arg)
    return flags


def declare_exceptions(ctx, records):
    """Count eligible primary actions separately from observed diagnostic matches."""
    for name in ("compiler_warnings", "macro_exceptions"):
        for index, item in enumerate(ctx.rules[name]):
            entry = dict(item, scope="policy", rule=item["id"])
            if name == "compiler_warnings" and "file" in item:
                entry.update(scope="file", eligible_actions=sum(
                    project_path(ctx.root, record["file"]) == item["file"]
                    and item["requires_flag"] in warning_flags(record)
                    and record["state"] == "complete" for record in records
                ))
            ctx.findings.declare(f"{name}/{index}", entry)


def matches_macro(item, row, root, kernel):
    if item["id"] != row["checker"] or item["message"] != row["message"]:
        return False
    if "source_pattern" in item:
        spelling = source_bytes(row["file"])[row["offset"] :].decode(errors="replace")
        if not re.match(item["source_pattern"], spelling):
            return False
    roots = [root] if item["origin"] == "project" else kernel
    notes = row["notes"]
    if row["checker"] == ASSIGNMENT:
        # A caller's assignment also lists the wrapper. Require the final
        # expansion to point at the actual '=' inside the reviewed macro.
        if not notes or not notes[-1]["file"]:
            return False
        if not source_bytes(notes[-1]["file"]).startswith(b"=", notes[-1]["offset"]):
            return False
        notes = notes[-1:]
    return any(
        note["message"] == f"expanded from macro '{item['macro']}'"
        and any(Path(note["file"]).is_relative_to(tree) and
                Path(note["file"]) == (tree / item["file"]).resolve() for tree in roots)
        for note in notes
        if note["file"]
    )


def classify(records, policy, root):
    rule = next((row for row in policy["external_diagnostics"] if row["origin"] == "kernel"), None)
    for record in records:
        kernel = [Path(tree) for tree in record["kernel_roots"]]
        flags = warning_flags(record) if policy["compiler_warnings"] else set()
        for row in record["findings"]:
            external = rule and any(Path(row["file"]).is_relative_to(tree) for tree in kernel)
            primary = project_path(root, row["file"])
            warnings = [i for i, item in enumerate(policy["compiler_warnings"])
                        if item["id"] == row["checker"] and item["requires_flag"] in flags
                        and ("file" not in item or item["file"] == primary)]
            macros = [i for i, item in enumerate(policy["macro_exceptions"])
                      if matches_macro(item, row, root, kernel)]
            row["policy_matches"] = [f"compiler_warnings/{i}" for i in warnings]
            row["policy_matches"].extend(f"macro_exceptions/{i}" for i in macros)
            if external:
                row.update(disposition="kernel", reason=rule["reason"])
            elif warnings or macros:
                first = (policy["compiler_warnings"][warnings[0]] if warnings
                         else policy["macro_exceptions"][macros[0]])
                row.update(disposition="compiler compatibility" if warnings else f"{first['origin']} macro",
                           exception=first, reason=first["reason"])
            else:
                row["disposition"] = "active"
