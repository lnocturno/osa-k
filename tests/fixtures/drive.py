"""Exercise a driver directly using the same planned inputs as a managed check."""

import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from osa_k.arguments import parse_run
from osa_k.execution.context import AnalysisContext
from osa_k.execution.plan import CheckPlan
from osa_k.project import discover
from osa_k.reporting.reports import Reports
from osa_k.registry import ANALYZERS
from osa_k.runtime.process import entrypoint, executable_path


if __name__ == "__main__":
    root, directory, *argv = sys.argv[1:]
    args, selection = parse_run(argv)
    tool = args.tool
    if args.verbose:
        os.environ["V"] = "1"
    try:
        project = discover(Path(root), config_dir=directory)
        plan = CheckPlan.prepare(project, tool, selection, args.compile_commands, args.compile_manifest)
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        sys.exit(2)
    def drive():
        cache = Path(root) / ".osa-k"
        cache.mkdir(parents=True, exist_ok=True)
        outputs = Reports(cache, cache / f"{tool}.summary.log")
        outputs.summary.unlink(missing_ok=True)
        inputs = plan.inputs()
        if inputs.needs_export:
            from osa_k.compilation.export import shared_export
            from osa_k.execution.plan import RunPlan
            from osa_k.execution.runner import with_environment
            folder = Path(tempfile.mkdtemp(dir=cache)) / "compilation"
            inputs = plan.inputs(*shared_export(folder, with_environment(project, 1), [tool],
                                                RunPlan([plan], {}).export_scope))
        binary = executable_path(tool) if ANALYZERS[tool].checker else None
        ctx = AnalysisContext.create(project, tool, reports=outputs, compilation=inputs, binary=binary)
        result = ANALYZERS[tool].execute(ctx, plan.selection)
        if outputs.summary.exists():
            print(outputs.summary.read_text(), end="")
        return result.driver_status

    sys.exit(entrypoint(drive))
