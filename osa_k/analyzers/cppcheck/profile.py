"""Prepare a compiler context and execute one native Cppcheck profile."""

from contextlib import ExitStack
from dataclasses import dataclass
import json
import os
import re
import subprocess
import sys
import shutil
import tempfile
import time
from pathlib import Path

from osa_k.runtime.files import compress
from .adaptation import AdaptedInput, adapt
from .settings import OPTIONS
from .callbacks import callback_advice
from .compiler import CompilerContext
from .diagnostics import FINDINGS_EXIT, assess
from .exceptions import unmatched_advice
from .system_headers import dependency_advice, external_advisories, project_advice


@dataclass(frozen=True)
class ProfilePlan:
    name: str
    roots: list[str]
    target: Path | None
    include: Path | None
    batches: list[tuple[dict, list[AdaptedInput]]]

    def project_inputs(self, root):
        """Return the concrete source and header inputs selected by this profile."""
        paths = {self.include} if self.include else set()
        for _, inputs in self.batches:
            for item in inputs:
                paths.add(item.entry.source)
                paths.update(path for path in item.forced if item.retained(path) and path.is_relative_to(root))
        return paths

    def feature_inputs(self, ctx):
        """A forced model can include a header registered by another profile."""
        paths = self.project_inputs(ctx.root).union(ctx.scope.tracked())
        paths.update(Path(name) for name in ctx.policy.models if name.endswith(".h"))
        return paths


def prepare_command(ctx, plan, inputs, build, result, headers, compiler):
    commands = [item.entry for item in inputs]
    sources = [command.source for command in commands]
    profile = plan.name
    profile_build = ctx.settings["profiles"][profile]
    policy = ctx.rules
    checker_report = build / "checkers.log"
    adapted = build / "adapted.json"
    include_args = [f"-I{ctx.root}/{path}" for path in profile_build["include_dirs"]]
    advice = [rule for rule in policy["advisories"] if profile in rule["profiles"] and "file" in rule]
    reviewed = [group for group in policy["omitted_system_headers"] if profile in group["profiles"]]
    advice += project_advice(ctx, set(sources) | set(ctx.scope.tracked()), reviewed)
    overlays = {}
    userspace = profile_build["kind"] == "userspace"
    if userspace or ctx.header_search.required:
        sites, result["dependency_files"] = dependency_advice(
            ctx.root, commands, plan.roots if userspace else [], reviewed,
            ctx.header_search, headers, overlays, include_args
        )
        advice.extend(sites)
        advice.extend(external_advisories(ctx, profile, commands, include_args, overlays, result["dependency_files"]))
        for path, digest in ctx.header_search.digests.items():
            ctx.sources.input_sha256[f"header/{path}"] = digest
    result["adaptation"] = adapt(inputs, adapted, compiler=compiler, overlays=overlays)
    advice += unmatched_advice(ctx.sources.inline_exceptions, policy)
    advice += callback_advice(ctx.root, sources, policy, profile)
    result["callback_pattern_matches"] = {
        rule["name"]: 0 for rule in policy["callback_patterns"] if profile in rule["profiles"]
    }
    result["advisory_rules"] = advice
    args = [
        "-j",
        str(ctx.jobs),
        f"--cppcheck-build-dir={build / 'cache'}",
        f"--checkers-report={checker_report}",
        f"--platform={compiler.directory / 'platform.xml'}",
    ]
    advice_path = build / "exitcode.suppressions"
    advice_path.write_text(
        "".join(
            f"{rule['id']}:{filename}"
            + (f":{rule['line']}" if "line" in rule else "")
            + "\n"
            for rule in advice
            if "unmatched_id" not in rule
            for filename in rule.get("native_files", (ctx.root / rule["file"],))
        )
    )
    args.append(f"--exitcode-suppressions={advice_path}")
    libraries = [str(ctx.root / path) if "/" in path else path for path in profile_build["libraries"]]
    args.append("--library=" + ",".join(libraries))
    args.extend(include_args)
    args.extend("-U" + name for name in profile_build["undefines"])
    if plan.include:
        args.append(f"--include={plan.include}")
    enabled = ",".join(policy["enabled"])
    if "missingInclude" not in policy["enabled"]:
        enabled += ",missingInclude"
    if (result.get("batch", 1) == 1 and (not plan.target or plan.target.suffix == ".h")
            and policy["enable_unused_functions_in_full_project"]):
        enabled += ",unusedFunction"
    if policy["inconclusive"]:
        args.append("--inconclusive")
    return [
        ctx.executable,
        "--enable=" + enabled,
        *OPTIONS,
        "--check-level=" + policy["check_level"],
        f"--error-exitcode={FINDINGS_EXIT}",
        "--xml", "--xml-version=2",
        *args,
        f"--project={adapted}",
    ]


def compact_progress(ctx, source, destination, sources):
    """Omit only known progress-line configuration lists; retain raw stdout separately."""
    selected = set(sources)
    with source.open("rb") as stream, destination.open("wb") as output:
        for data in stream:
            match = re.match(r"Checking (.+?)(?: \.\.\.|:)", os.fsdecode(data))
            if (
                match
                and data.rstrip().endswith(b"...")
                and str((ctx.root / match[1]).resolve()) in selected
            ):
                output.write(os.fsencode(f"Checking {match[1]} ...\n"))
            else:
                # Unknown text may be a tool error; never filter it.
                output.write(data)


def run_profile(ctx, plan, log, checkers):
    """Probe the complete profile before allowing any batch to start."""
    row = plan.batches[0][0]
    try:
        with ctx.measure("adaptation"):
            directory = Path(tempfile.mkdtemp(prefix=f"compiler-{plan.name}-", dir=log.parent))
            build = ctx.settings["profiles"][plan.name]
            compiler = CompilerContext(directory, plan.feature_inputs(ctx), kernel=build["kind"] == "kernel",
                                       source_macros=build["source_macros"])
            for row, inputs in plan.batches:
                row["state"] = "preparing compiler context"
                row["compiler_contexts"] = compiler.batch_records(inputs)
                row["state"] = "ready"
            compiler.save()
        for row, inputs in plan.batches:
            with ExitStack() as headers:
                run_batch(ctx, plan, inputs, log, checkers, row, headers, compiler)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        row.update(state="failed", status=2, failures=[str(error)])


def run_batch(ctx, plan, inputs, log, checkers, result, headers, compiler):
    profile = plan.name
    result.update(mode="configured", checked_sources=[], native_status=None, state="selected")
    print(f"Cppcheck: {profile} analysis", file=sys.stderr, flush=True)
    # Retain commands, progress and raw diagnostics even after interruption.
    build = Path(tempfile.mkdtemp(prefix=f"cppcheck-{profile}-", dir=log.parent))
    result["directory"] = str(build)
    result["status"] = 2
    manifest = build / "invocation.json"
    checker_report = build / "checkers.log"
    analysis = build / "analysis.xml"
    progress = build / "progress.log"
    displayed_progress = build / "progress.compact.log"
    manifest.write_text(json.dumps(result, indent=2) + "\n")
    (build / "compile_commands.json").write_text(
        json.dumps([item.entry.as_entry() for item in inputs], indent=2) + "\n"
    )
    with ctx.measure("adaptation"):
        command = prepare_command(ctx, plan, inputs, build, result, headers, compiler)
    result.update(command=command, state="started", status=2)
    manifest.write_text(json.dumps(result, indent=2) + "\n")
    cache = build / "cache"
    cache.mkdir()
    try:
        began = time.monotonic()
        with ctx.measure("native"), analysis.open("wb") as output, progress.open("wb") as stdout:
            result["native_status"] = ctx.process.run(
                command, stdout=stdout, stderr=output, progress=f"Cppcheck ({profile})"
            ).returncode
    finally:
        ctx.timing.setdefault("batches", []).append(dict(profile=profile, batch=result["batch"],
                                                         wall_seconds=round(time.monotonic() - began, 6)))
        shutil.rmtree(cache)
        # Keep all diagnostic text. Raw stdout also retains the huge CONFIG_* progress lists.
        if progress.is_file():
            compact_progress(ctx, progress, displayed_progress, result["selected_sources"])
            compress(progress)
        compress(build / "adapted.json")
        compress(build / "compile_commands.json")
        with log.open("ab") as output:
            output.write(f"\n=== Cppcheck {profile}: {build} ===\n".encode())
            output.write(f"Raw progress and configuration lists: {progress}.zst\n".encode())
            if displayed_progress.is_file():
                ctx.reports.copy_output(displayed_progress, output)
        if checker_report.is_file():
            with checkers.open("ab") as output:
                output.write(f"\n=== Cppcheck {profile} ===\n".encode())
                ctx.reports.copy_output(checker_report, output)
        manifest.write_text(json.dumps(result, indent=2) + "\n")
    with ctx.measure("assessment"):
        assess(ctx, result, displayed_progress.read_text(errors="replace"), analysis, checker_report, log)
    displayed_progress.unlink()
    manifest.unlink()
    return result["status"]
