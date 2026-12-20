"""Combine native logs and select diagnostics within the requested source scope."""

from pathlib import Path
import re

from osa_k.reporting.findings import project_path
from .exceptions import Exceptions
from .records import DIAGNOSTIC, POSITION, diagnostic_kind


def build_status(line, diagnostic):
    # The module Makefile prints flags such as -Wno-error as build status.
    return line.startswith("Extra cflags:") or (
        not diagnostic and re.match(r"\s*(CC|CHECK|LD|MODPOST|BTF)\s+|make(\[[0-9]+\])?:", line)
    )


def included_source(line, name, selected, included):
    if ": note: in included file" in line:
        return selected
    return included and name.endswith(".h")


def primary_file(line, diagnostic):
    if diagnostic:
        return diagnostic["file"]
    # Context lines can carry a position without a severity.
    match = (re.match(POSITION, line)
             or re.match(r"(.+?):(?: note: in included file| In function)", line))
    return match[1] if match else None


def selected_diagnostics(ctx, lines, allowed, directory, *, all_headers):
    printing = included = False

    for line in lines:
        diagnostic = DIAGNOSTIC.match(line)
        alert = diagnostic or re.search(r"\b(warn(?:ing)?|error)\b", line, re.IGNORECASE)
        if build_status(line, alert):
            printing = included = False
            continue
        match = re.match(r"(In file included from |\s+from )" + POSITION, line)
        if match:
            name = match["file"]
            path = (directory / name).resolve()
            included = path in allowed or (match[1] != "In file included from " and included)
            printing = included
            if printing and not ctx.scope.exclusion(path):
                yield line, None
            continue
        if line.startswith("In file included from "):
            included = False
        name = primary_file(line, diagnostic)
        if name:
            path = (directory / name).resolve()
            included = included_source(line, name, path in allowed, included)
            printing = not ctx.scope.exclusion(path) and (
                path in allowed or included or all_headers and name.endswith(".h"))
            if printing:
                yield line, diagnostic
        elif alert:
            # Unknown formats cannot safely be attributed to an excluded file.
            printing = True
            included = False
            yield line, diagnostic
        elif printing and re.match(r"[^\S\n]|note:", line):
            yield line, None


def select_findings(ctx, records, files, tool, *, explicit):
    selected = ctx.reports.log_path(tool + ".selected.log")
    allowed = {(ctx.root / name).resolve() for name in files}
    findings = 0
    exceptions = Exceptions(ctx)
    with selected.open("w", errors="surrogateescape") as output:
        for row in records:
            if not row["log"].is_file():
                continue
            with row["log"].open(errors="surrogateescape") as source:
                # Include context belongs to this invocation, never its neighbor.
                current = None
                reviewed = exceptions.matcher(row)
                directory = Path(row["directory"])
                headers = not explicit and Path(row["file"]) in allowed
                for line, match in selected_diagnostics(ctx, source, allowed, directory, all_headers=headers):
                    if match and diagnostic_kind(match, tool) == "finding":
                        filename = (directory / match["file"]).resolve() if match["file"] else None
                        message = line[match.end():].lstrip(": ").rstrip()
                        key = reviewed(filename, match["function"], message)
                        current = ctx.findings.add(
                            severity=match["severity"].lower(), rule=None,
                            **ctx.findings.location(ctx.root, filename),
                            line=int(match["line"]) if match["line"] else None,
                            column=int(match["column"]) if match["column"] else None,
                            function=match["function"],
                            message=message, matches=[key] if key else [],
                            action={"source": project_path(ctx.root, row["file"])})
                        findings += int(not key)
                    elif current and (": note:" in line or line.startswith("note:")):
                        current["context"].append(line.rstrip().replace(str(ctx.root) + "/", ""))
                    else:
                        current = None
                    if not current or not current["suppressed"]:
                        output.write(line)
    return findings


def collect_logs(log, records, probes, tool):
    frontend = []
    with log.open("wb") as output:
        for row in [*records, *probes]:
            if not row["log"].is_file():
                row["frontend_failed"] = True
                continue
            raw = row["log"].read_bytes()
            if row["skipped"]:
                heading = f"SKIPPED {row['file']} ({row['skipped']}: {row['reason']})"
            else:
                kind = "PROBE" if row in probes else "CHECKER"
                heading = f"{kind} {row['file']} ({row['state']}, exit {row['returncode']})"
            output.write((heading + "\n").encode())
            output.write(raw)
            if raw and not raw.endswith(b"\n"):
                output.write(b"\n")
            errors = [
                line
                for line in raw.decode(errors="replace").splitlines()
                if diagnostic_kind(DIAGNOSTIC.match(line), tool) == "frontend"
            ]
            row["frontend_failed"] = bool(errors)
            frontend.extend(errors)
    return frontend
