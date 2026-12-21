"""Run a native analyzer using the selected project rules."""

import argparse
from pathlib import Path

from osa_k.execution.selection import Selection
from osa_k.registry import ANALYZERS


class ArgumentParser(argparse.ArgumentParser):
    """Require exact long options at every level, including subcommands."""

    def __init__(self, **kwargs):
        super().__init__(allow_abbrev=False, **kwargs)


def project_options(parser):
    parser.add_argument("--root", type=Path, help="source checkout")
    parser.add_argument("--project", help="assert the name in project.json")
    parser.add_argument("--config-dir", help="absolute or repository-relative configuration directory")


def analysis_options(parser):
    parser.add_argument("--rule", help="select one Coccinelle rule path")
    parser.add_argument("--profile", help="Cppcheck profile name")
    parser.add_argument("--scope", help="compiler target for CSA or clang-tidy (default: all)")
    parser.add_argument("--compile-commands", type=Path,
                        help="reuse a configured compilation database for Clang and Cppcheck")
    parser.add_argument("--compile-manifest", type=Path, metavar="FILE",
                        help="export JSON required with a supplied database for multiple targets "
                             "or a full scan with required build sources")


def run_selection(parser, args):
    files = args.files
    mode, base = "full", None
    if args.base is not None or args.commits is not None:
        if args.tool != "checkpatch" or files:
            parser.error("--base and --commits require Checkpatch without files")
        mode, base = ("diff", args.base) if args.base is not None else ("commits", args.commits)
    elif args.tool == "checkpatch" and "-" in files:
        if len(files) != 1:
            parser.error("Checkpatch stdin must be the only input")
        mode, files = "stdin", []
    elif files:
        for value in files:
            if value.startswith("-"):
                parser.error(f"Unsupported option: {value}")
        if args.tool in {"cppcheck", "coccicheck"} and files == ["all"]:
            parser.error(f"Omit 'all' to run {args.tool} without a file filter")
        mode = "files"
    rule = args.rule
    if rule is not None:
        mode = "rule"
    return Selection(mode, tuple(files), base, args.profile, args.scope, rule)


def parse_run(argv):
    parser = ArgumentParser(prog="osa-k run", description=__doc__)
    parser.add_argument("tool", choices=(*ANALYZERS, "all"))
    project_options(parser)
    analysis_options(parser)
    parser.add_argument("--jobs", metavar="N", help="parallel jobs for builds and analysis")
    parser.add_argument("--run-dir", type=Path, help="create a new directory for the entire invocation")
    parser.add_argument("--require-coverage", action="store_true", help="fail if any requested analyzer skips all inputs")
    parser.add_argument("--audit", action="store_true", help="save an informational audit.json with each complete report")
    parser.add_argument("--verbose", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--base", help="Checkpatch working tree diff against this revision")
    mode.add_argument("--commits", help="Checkpatch individual commits since this revision")
    parser.add_argument("files", nargs="*", help="source paths or a Checkpatch patch on stdin (-)")
    args = parser.parse_intermixed_args(argv)
    selection = run_selection(parser, args)
    if args.tool == "all":
        if selection != Selection():
            parser.error("all requires a full project scan. Omit selectors")
    else:
        try:
            selection.validate(ANALYZERS[args.tool])
        except ValueError as error:
            parser.error(str(error))
    if selection.scope == "all":
        selection = Selection()
    validate_database(parser, args, [args.tool])
    return args, selection


def validate_database(parser, args, tools):
    if args.compile_manifest:
        if not args.compile_commands:
            parser.error("--compile-manifest requires --compile-commands")
        if not args.compile_manifest.is_file():
            parser.error(f"missing compilation manifest: {args.compile_manifest}")
        args.compile_manifest = args.compile_manifest.resolve()
    if args.compile_commands:
        if not any(tool == "all" or ANALYZERS[tool].family == "compilation" for tool in tools):
            parser.error("--compile-commands requires a configured database consumer")
        if not args.compile_commands.is_file():
            parser.error(f"missing compilation database: {args.compile_commands}")
        args.compile_commands = args.compile_commands.resolve()
