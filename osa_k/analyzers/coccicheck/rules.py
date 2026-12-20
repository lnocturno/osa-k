"""Select report rules, validate options and add completion markers."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from osa_k.kernel_scripts import rules_directory
from .compat import adapt

REPORT_DECLARATION = re.compile(r"^\s*virtual\s+(\w+\s*,\s*)*report([\s,]|$)", re.MULTILINE)


STARTED = "OSA_K_COCCI_STARTED"
COMPLETE = "OSA_K_COCCI_COMPLETE"


def instrument_rule(rule, destination):
    text, details = adapt(rule, rule.read_bytes())
    first = re.search(r"^@", text, re.MULTILINE)
    if not first:
        raise ValueError(f"Coccinelle rule has no semantic patch: {rule}")
    initialize = f'@initialize:python@\n@@\nprint("{STARTED}", flush=True)\n\n'
    finalize = f'\n@finalize:python@\n@@\nprint("{COMPLETE}", flush=True)\n'
    destination.write_text(
        text[: first.start()] + initialize + text[first.start() :] + finalize,
        errors="surrogateescape",
    )
    destination.with_suffix(".json").write_text(json.dumps(details, indent=2) + "\n")
    return details


def diagnostic_options(options):
    read_only_options(options)
    for option in options:
        if option.split("=", 1)[0] in {
            "--filter-define-error",
            "--filter-msg-define-error",
            "--filter-msg",
        }:
            raise ValueError(f"Coccinelle frontend diagnostics must remain visible: {option}")
    # Quiet rule metadata must not hide frontend errors or handling records.
    return [option for option in options if option not in {"--quiet", "--very-quiet", "-q"}]


def read_only_options(options):
    for option in options:
        if option.split("=", 1)[0] in {"--jobs", "--max", "--index", "--file-groups"}:
            raise ValueError(f"Coccinelle worker selection is managed by OSA-K: {option}")
        if option in {"--in-place", "--out-place", "--suffix"} or option.startswith(
            ("--suffix=", "-o")
        ):
            raise ValueError(f"Coccinelle checks are read-only; unsupported option: {option}")


def metadata(text, name):
    match = re.search(r"^//[^\S\n]*" + name + r":[^\S\n]*(.*)$", text, re.MULTILINE)
    return match[1] if match else ""


def native_options():
    includes = os.environ.get("LINUXINCLUDE", "").replace("-I", "-I ")
    options = includes.replace(" -include", " --include").split()
    extra = os.environ.get("SPflags", "").split()
    return diagnostic_options(options) + diagnostic_options(extra)


def select_rules(ctx, spatch, rule=None):
    common = native_options()
    directory = Path(rule).parent if rule else rules_directory()
    if rule:
        paths = [Path(rule)]
    else:
        if not directory.is_dir():
            raise ValueError(f"Coccinelle rules directory does not exist: {directory}")
        paths = sorted(
            path for path in directory.rglob("*.cocci") if path.is_file() and not path.is_symlink()
        )
        if not paths:
            raise ValueError(f"No Coccinelle rules found in {directory}")
    version_output = ctx.process.run(
        [spatch, "--version"], stdout=subprocess.PIPE, check=True
    ).stdout.decode()
    match = re.search(r"^spatch version (\S+)", version_output, re.MULTILINE)
    version = match[1] if match else ""
    rules = []
    skipped = []
    for path in paths:
        if not path.is_file():
            raise ValueError(f"Coccinelle rule does not exist: {path}")
        content = path.read_bytes()
        text = content.decode(errors="surrogateescape")
        lines = text.splitlines()
        if (
            any(re.match(r"\s*virtual\s+", line) for line in lines)
            and not (any(REPORT_DECLARATION.match(line) for line in lines))
        ):
            if not ctx.rules["skip_non_report_rules"]:
                raise ValueError(f"{path}: report mode is not supported")
            print(f"Skipping {path}: report mode is not supported.", file=sys.stderr)
            name = path.relative_to(directory).as_posix()
            ctx.sources.remember(f"skipped_rule/{name}", content)
            skipped.append(dict(rule=name, reason="no_report_mode"))
            continue
        required = metadata(text, "Requires")
        # Preserve GNU version ordering, including prerelease suffixes in installed tools.
        if required and (
            not version
            or ctx.process.run(
                ["sort", "-CV"], input=(required + "\n" + version + "\n").encode()
            ).returncode
        ):
            raise ValueError(
                f"{path} requires spatch {required}; installed version: {version or 'unknown'}"
            )
        options = diagnostic_options(metadata(text, "Options").split())
        rules.append((path, [*options, *common]))
    if not rules:
        raise ValueError("No Coccinelle rules support the requested mode.")
    return rules, skipped
