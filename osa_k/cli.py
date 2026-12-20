"""Run a native analyzer using the selected project rules."""

import argparse
from dataclasses import replace
import json
import os
import subprocess
import sys
from pathlib import Path

from osa_k import SCHEMA_VERSION, __version__
from osa_k.arguments import ArgumentParser, analysis_options, parse_run, project_options, validate_database
from osa_k.integration.scope import Scope
from osa_k.kernel_scripts import checkpatch_script
from osa_k.runtime import process
from osa_k.runtime.jobs import resolve_jobs
from osa_k.execution.worker import dispatch
from osa_k.policy import resolution as policy
from osa_k.project import discover, repository
from osa_k.registry import ANALYZERS


def resolve_project(args):
    root = repository(args.root or Path.cwd())
    if args.config_dir == "":
        raise ValueError("--config-dir requires a nonempty directory")
    return discover(root, args.project, config_dir=args.config_dir)


def policy_main(argv):
    from osa_k.reporting.policy import text_report

    parser = ArgumentParser(prog="osa-k policy")
    project_options(parser)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("action", choices=("show", "files", "exceptions", "validate", "audit"))
    parser.add_argument("--run", type=Path, help="invocation directory or .tar.zst archive to audit")
    parser.add_argument("--baseline", type=Path, help="earlier invocation directory or .tar.zst archive")
    parser.add_argument("tool", nargs="?", choices=(*ANALYZERS, "all"), default="all")
    args = parser.parse_intermixed_args(argv)
    if args.action == "audit":
        if args.tool == "all" or args.run is None:
            parser.error("audit requires one analyzer and --run PATH")
        if any(value is not None for value in (args.config_dir, args.root, args.project)):
            parser.error("audit uses the saved report only. Omit project selection options")
        from osa_k.reporting.audit import audit, render
        try:
            result = audit(args.tool, args.run, args.baseline)
            print(json.dumps(result, indent=2) if args.format == "json" else render(result))
        except (AttributeError, IndexError, KeyError, TypeError) as error:
            raise ValueError(f"Invalid report data: {error}") from error
        return 0
    if args.run or args.baseline:
        parser.error("--run and --baseline require audit")
    project = resolve_project(args)
    root = project.paths.root
    results = []
    for name in project.select(args.tool):
        if args.action in {"show", "exceptions"}:
            results.append(policy.describe(name, root, project))
            continue
        resolved = policy.resolve(name, root, project)
        resolved.model_hashes()
        config = resolved.rules
        if args.action == "files":
            files = [path.relative_to(root).as_posix() for path in Scope(root, config).tracked()]
            results.append({"analyzer": name, "coverage": config["coverage"],
                            "selected_tracked_files": files, "count": len(files)})
        else:
            results.append({"analyzer": name, "policy": "valid"})
    print(json.dumps(results, indent=2) if args.format == "json"
          else text_report(results, args.action))
    return 0


def build_expectations(parser):
    parser.add_argument("--expect-build", action="append", default=[], metavar="NAME=VALUE",
                        help="require an exact compilation producer variable (repeatable)")


def report_command(argv):
    from osa_k.reporting.verify import verify

    parser = ArgumentParser(prog="osa-k report")
    actions = parser.add_subparsers(dest="action", required=True)
    common = ArgumentParser(add_help=False)
    common.add_argument("--format", choices=("text", "json"), default="text")
    packing = actions.add_parser("pack", parents=[common], help="archive a complete or failed invocation")
    packing.add_argument("--run", type=Path, required=True, help="invocation directory containing result.json")
    packing.add_argument("--output", type=Path, required=True, help="new .tar.zst file outside the invocation")
    findings = actions.add_parser("findings", parents=[common], help="read saved diagnostics")
    verify_parser = actions.add_parser("verify", parents=[common], help="check the saved verdict")
    for reader in (findings, verify_parser):
        reader.add_argument("--run", type=Path, required=True, help="invocation directory or .tar.zst archive")
    findings.add_argument("--analyzer", choices=ANALYZERS, help="required for a run with multiple analyzers")
    findings.add_argument("--grouped", action="store_true", help="group repeated Cppcheck locations")
    verify_parser.add_argument("--analyzer", choices=(*ANALYZERS, "all"), help="expected run command")
    verify_parser.add_argument("--examples", type=int, default=0, metavar="N",
                               help="include up to N active diagnostic examples per analyzer")
    verify_parser.add_argument("--expect-status", type=int, help="observed run process exit code")
    build_expectations(verify_parser)
    verify_parser.add_argument("--expect-database", help="expected original supplied database path")
    verify_parser.add_argument("--project", help="expected project name")
    verify_parser.add_argument("--mode", help="expected selection mode")
    verify_parser.add_argument("--base", help="expected resolved comparison commit ID")
    verify_parser.add_argument("--commit", help="expected project commit ID")
    verify_parser.add_argument("--kit-commit", help="expected OSA-K commit ID")
    verify_parser.add_argument("--require-clean-worktrees", action="store_true", help="require both recorded trees to be clean")
    extent = verify_parser.add_mutually_exclusive_group()
    extent.add_argument("--require-full", action="store_true",
                        help="require an unrestricted scan with verified compiler inputs where applicable")
    extent.add_argument("--require-profile", help="require one complete Cppcheck profile")
    extent.add_argument("--require-scope", help="require one complete CSA or clang-tidy target")
    verify_parser.add_argument("--compile-manifest", type=Path, help="match a combined or target export")
    verify_parser.add_argument("--require-coverage", action="store_true", help="require positive coverage for each check")
    args = parser.parse_args(argv)
    if args.action == "verify" and args.examples < 0:
        parser.error("--examples must be nonnegative")
    if args.action == "pack":
        from osa_k.reporting.archive import pack
        result = pack(args.run, args.output)
        print(json.dumps(result, indent=2) if args.format == "json"
              else f"{args.output}: {result['original_bytes']} -> {result['bytes']} bytes, SHA256 {result['sha256']}")
        return 0
    if args.action == "findings":
        from osa_k.reporting.diagnostics import show
        return show(args)
    try:
        run = verify(args)
    except (ValueError, OSError) as error:
        if args.format == "json":
            print(json.dumps(dict(schema_version=SCHEMA_VERSION, state=getattr(error, "state", "invalid"),
                                  message=str(error), failures=getattr(error, "failures", []))))
        raise
    if args.format == "json":
        print(json.dumps(run, indent=2))
    else:
        for name, record in run["runs"].items():
            print(f"{record['project']} {name} ({record['selection']['mode']}): {record['outcome']}")
            for example in record["diagnostics"]["examples"]:
                path = example["file"] or example["external_file"] or "<unknown>"
                line = example["line"] or "?"
                print(f"  {path}:{line} [{example['rule'] or example['severity']}] {example['message']}")
    return run["index"]["status"]


def run_command(argv):
    from osa_k.execution.runner import run_checks

    args, inputs = parse_run(argv)
    jobs = resolve_jobs(args.jobs)
    project = resolve_project(args)
    tools = project.select(args.tool)
    if args.compile_commands and not any(ANALYZERS[name].family == "compilation" for name in tools):
        raise ValueError("--compile-commands requires a configured database consumer")
    return process.entrypoint(lambda: run_checks(
        project, tools, inputs, database=args.compile_commands,
        manifest=args.compile_manifest, jobs=jobs, verbose=args.verbose,
        requested=args.tool, run_dir=args.run_dir, audit=args.audit, require_coverage=args.require_coverage,
    ))


def validate_project(project, args):
    root = project.paths.root
    for name in project.spec.tools:
        policy.validate_references(name, root, project)
    if any(ANALYZERS[name].family == "kbuild" for name in project.spec.tools):
        project.ops.require("kbuild_check")
    deferred = project.ops.check_commands() if args.check_ops else []
    if args.format == "text":
        if deferred:
            print("Executable lookup deferred until build_context: " + ", ".join(deferred))
        print(f"{project.spec.name}: valid configuration for {', '.join(project.spec.tools)}")
        return 0
    capabilities = {}
    for name in project.spec.tools:
        spec = ANALYZERS[name]
        capabilities[name] = {
            "family": spec.family,
            "requirements": spec.requirements(project.ops),
            "selectors": spec.selectors, "coverage_units": spec.coverage_units,
        }
    ops = project.ops
    print(json.dumps({
        "schema_version": SCHEMA_VERSION, "project": project.spec.name, "config_version": project.rules["version"],
        "analyzers": project.spec.tools, "capabilities": capabilities,
        "ops": {"implements": list(ops.commands), "deferred": deferred,
                "checked": bool(args.check_ops and ops.commands and not deferred)},
        "targets": ops.targets, "build_variables": project.spec.build_variables,
        "compile_scopes": ["all", *ops.targets] if "compile_commands" in ops.commands else [],
    }, indent=2))
    return 0


def export_path(option, value):
    path = Path(value)
    destination = path.parent.resolve() / path.name
    if (os.path.basename(value) in {"", ".", ".."} or destination.is_symlink()
            or (destination.exists() and not destination.is_file())):
        raise ValueError(f"{option} requires a regular file path: {path}")
    return destination


def compile_commands(project, args):
    from osa_k.compilation.export import publish_database
    from osa_k.execution import runner

    scope = args.scope if args.scope is not None else "all"
    project.ops.require_export(scope)
    jobs = resolve_jobs(args.jobs)
    destination = export_path("--output", args.output)
    build_log = None
    if args.build_log is not None:
        build_log = export_path("--build-log", args.build_log)
        if (build_log.is_relative_to(destination) or destination.is_relative_to(build_log)
                or (build_log.exists() and destination.exists() and build_log.samefile(destination))):
            raise ValueError("--output and --build-log require distinct file paths")
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    if build_log is not None:
        Path(args.build_log).parent.mkdir(parents=True, exist_ok=True)
        # Even a failed build_context must not leave the previous run's diagnostics.
        build_log.unlink(missing_ok=True)
    _, project = runner.build_context(runner.with_environment(project, jobs), jobs)
    result = publish_database(project, scope, destination, build_log=build_log)
    print(json.dumps(result, indent=2) if args.format == "json"
          else f"{project.spec.name}: exported {result['total_commands']} commands to {destination}")
    return 0


def selected_project(args):
    try:
        project = resolve_project(args)
        if args.action in {"plan", "probe"}:
            for name in args.analyzer or ():
                project.select(name)
    except (ValueError, OSError) as error:
        if args.action == "probe" and args.format == "json":
            from osa_k.execution.probe import configuration_error
            print(json.dumps(configuration_error(error)))
        raise
    if args.format == "json":
        project = replace(project, ops=replace(project.ops, redirect_stdout=True))
    return project


def inspect_project(parser, args, project):
    from osa_k.execution.probe import probe_project
    names = args.analyzer or project.spec.tools
    if len(set(names)) != len(names):
        parser.error("Choose each analyzer at most once")
    for selector in ("scope", "profile", "rule"):
        if getattr(args, selector) is not None and not any(selector in ANALYZERS[n].selectors for n in names):
            parser.error(f"No selected analyzer accepts --{selector}")
    validate_database(parser, args, names)
    if args.action == "plan":
        from osa_k.execution.plan import RunPlan
        from osa_k.execution.selection import inspection_selection

        selections = {inspection_selection(ANALYZERS[name], args) for name in names}
        if len(selections) != 1:
            parser.error("Select analyzers with the same scope or omit selectors")
        selection, = selections
        plan = RunPlan.prepare(project, names, selection, args.compile_commands, args.compile_manifest)
        record = plan.describe(project)
        if args.format == "json":
            print(json.dumps(record, indent=2))
        else:
            for name, row in record["checks"].items():
                print(f"{name}: {row['family']} ({', '.join(row['operations']) or 'no build'})")
            if plan.export_scope:
                print(f"Compilation export: {plan.export_scope}")
        return 0
    return process.entrypoint(lambda: probe_project(project, names, args))


def project_command(argv):
    parser = ArgumentParser(prog="osa-k project")
    actions = parser.add_subparsers(dest="action", required=True)
    common = ArgumentParser(add_help=False)
    common.add_argument("--format", choices=("text", "json"), default="text")
    offline = actions.add_parser("verify-commands", parents=[common])
    offline.add_argument("--project", required=True)
    offline.add_argument("--scope", default="all")
    offline.add_argument("--compile-commands", type=Path, required=True)
    offline.add_argument("--compile-manifest", type=Path, required=True)
    build_expectations(offline)
    project_options(common)
    for action in ("plan", "probe"):
        command = actions.add_parser(action, parents=[common])
        command.add_argument("--analyzer", choices=ANALYZERS, action="append")
        analysis_options(command)
    validation = actions.add_parser("validate", parents=[common])
    validation.add_argument("--check-ops", action="store_true",
                            help="check registered command executables")
    export = actions.add_parser("compile-commands", parents=[common])
    export.add_argument("--scope", help="declared compilation target or all (default)")
    export.add_argument("--output", required=True, metavar="FILE", help="destination for the database")
    export.add_argument("--build-log", metavar="FILE", help="save the current build log, including failed builds")
    export.add_argument("--jobs", metavar="N", help="parallel build jobs")
    args = parser.parse_args(argv)
    if args.action == "verify-commands":
        from osa_k.compilation.manifest import verify_commands
        record = verify_commands(args.compile_commands, args.compile_manifest, args.project, args.scope,
                                 expect_build=args.expect_build)
        print(json.dumps(record, indent=2) if args.format == "json"
              else f"{args.project}: verified {record['total_commands']} commands for {args.scope}")
        return 0
    project = selected_project(args)
    if args.action in {"plan", "probe"}:
        return inspect_project(parser, args, project)
    action = validate_project if args.action == "validate" else compile_commands
    if args.action == "validate" and args.format == "text":
        return action(project, args)
    return process.entrypoint(lambda: action(project, args))


CHECKOUT = Path(__file__).resolve().parents[1]
COMMANDS = {
    "run": "Run a configured analyzer or all analyzers",
    "report": "Verify a saved result or inspect its diagnostics",
    "project": "Validate project configuration or export compiler commands",
    "policy": "Inspect scope and settings or audit recorded exceptions",
    "replay": "Repeat a saved Checkpatch analysis on matching checkouts",
    "fetch": "Download a native tool snapshot into a new directory",
    "locate": "Locate the selected Checkpatch script",
    "self-test": "Run the autonomous checkout tests",
    "setup": "Link this checkout in ~/.local/bin",
    "install": "Install or update native tools on Fedora",
    "rebuild": "Rebuild native tools on Fedora",
    "status": "Show installed native tools",
    "check-updates": "Check upstream versions",
}


def setup():
    source = CHECKOUT / "osa-k"
    target = Path.home() / ".local/bin/osa-k"
    if not source.is_file():
        raise ValueError("Run setup from the osa-k checkout")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() and target.resolve() == source:
        pass
    elif target.is_symlink() or target.exists():
        raise ValueError(f"{target} already exists. Select one installation explicitly")
    else:
        target.symlink_to(source)
    print(f"{target} -> {source}")


def replay_command(args):
    from osa_k.execution.replay import replay
    parser = ArgumentParser(prog="osa-k replay", description=COMMANDS["replay"])
    project_options(parser)
    parser.add_argument("tool", choices=["checkpatch"])
    parser.add_argument("--run", type=Path, required=True, help="invocation directory or .tar.zst archive")
    args = parser.parse_args(args)
    return process.entrypoint(lambda: replay(resolve_project(args), args.run))


def fetch_command(args):
    from osa_k.analyzers.checkpatch import fetch
    parser = ArgumentParser(prog="osa-k fetch", description=fetch.__doc__)
    parser.add_argument("tool", choices=["checkpatch"])
    parser.add_argument("--revision", default="master", help="Linux master (default) or a full commit SHA")
    parser.add_argument("--output", type=Path, required=True, help="new snapshot directory")
    args = parser.parse_args(args)

    def publish():
        sha = fetch.fetch(args.revision, args.output)
        print(f"Checkpatch {sha} saved in {args.output}")
        return 0

    return process.entrypoint(publish)


def dispatch_command(argv):
    if argv and argv[0] in {"_driver", "_check"}:
        return dispatch(argv[0], argv[1:])
    commands = "\n".join(f"  {name:16} {help_text}" for name, help_text in COMMANDS.items())
    parser = ArgumentParser(
        prog="osa-k", description="Origin Static Analysis Kit", usage="osa-k COMMAND [OPTIONS]",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"Commands\n{commands}\n\nUse osa-k COMMAND --help for details.",
    )
    parser.add_argument("--version", action="version", version=f"osa-k {__version__}")
    parser.add_argument("command", choices=COMMANDS, help=argparse.SUPPRESS)
    action = parser.parse_args(argv[:1]).command
    args = argv[1:]
    handlers = {
        "run": run_command, "report": report_command, "project": project_command,
        "replay": replay_command, "fetch": fetch_command, "policy": policy_main,
    }
    if action in handlers:
        return handlers[action](args)
    if action in {"install", "status", "rebuild", "check-updates"}:
        from osa_k import installer
        return installer.main(argv)

    parser = ArgumentParser(prog=f"osa-k {action}", description=COMMANDS[action])
    if action == "self-test":
        from osa_k import self_test
        return self_test.main(parser, args, CHECKOUT)
    if action == "locate":
        parser.add_argument("tool", choices=["checkpatch"])
    parser.parse_args(args)
    if action == "locate":
        path = checkpatch_script().absolute()
        if not path.is_file() or not os.access(path, os.X_OK):
            print(f"{path}: install kernel development files or set CHECKPATCH_PATH", file=sys.stderr)
            return 3
        print(path)
        return 0
    return setup()


def main(argv=None):
    try:
        return dispatch_command(sys.argv[1:] if argv is None else argv)
    except KeyboardInterrupt:
        return 130
    except (OSError, ImportError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"osa-k: {error}", file=sys.stderr)
        return 2
