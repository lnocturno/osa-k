"""Small project shared by driver regressions, with no external checkout."""

from dataclasses import replace
import json
from pathlib import Path
import shutil
import sys
import tempfile
import textwrap
from functools import cache

from osa_k.compilation.database import parse_database
from osa_k.execution.context import AnalysisContext
from osa_k.reporting.reports import Reports
from osa_k.project import discover
from osa_k.policy.models import named_models
from osa_k.policy import resolution as policy

KIT = Path(__file__).resolve().parents[2]
CONFIG = Path("scripts/analyzers")


def read_database(path):
    return parse_database(Path(path).read_bytes(), path)


def write_executable(path, program):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n" + textwrap.dedent(program))
    path.chmod(0o755)


def forbid_execution(script):
    """Record any command invocation, including one whose failure is ignored."""
    marker = script.with_suffix(".called")
    script.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\nraise SystemExit(1)\n")
    return marker


def profile(name, root, target):
    module = target == "driver"
    return dict(name=name, roots=[root], shared_headers=[] if module else ["userspace/include", "src/include/uapi"],
                build=dict(target=target,
                    libraries=["gnu"] if module else ["gnu", "posix"],
                    include_dirs=[],
                    undefines=[] if module else ["__KERNEL__"]))


def copy_config(root, directory=CONFIG):
    dest = root / directory
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).with_name("sample_ops.py"), dest / "project_ops.py")
    sources = ["src", "userspace/reader", "userspace/writer", "userspace/include"]
    for source in sources:
        (root / source).mkdir(parents=True, exist_ok=True)
    shared = dict(version=1, name="sample", modules=["src"], source_suffixes=[".c", ".h"],
                  analyzers=["checkpatch", "csa", "clang-tidy", "cppcheck", "coccicheck", "sparse", "smatch"],
                  targets={"driver": "kernel", "programs": "userspace"},
                  scopes={"module": ["src"], "sources": sources},
                  exclude_files=[dict(glob="*.mod.c", reason="Generated module metadata.")],
                  exclude_directories=[dict(path="src/vendor", unless_env="INCLUDE_VENDOR=1",
                                            submodule=True, reason="External sources.")],
                  extra_exclusions_env="SAMPLE_EXCLUDE_DIRS",
                  ops=dict(commands={
                      "kbuild_check": dict(command=["make", "--no-silent", "-k", "build", "C=2", "V=0",
                                                    "CHECK={checker}"], lock=".osa-k/kbuild.lock"),
                      "compile_commands": dict(command=[sys.executable, str(dest / "project_ops.py"),
                                                        "{scope}", "{output}", "{log}"])}))
    (dest / "project.json").write_text(json.dumps(shared))

    def tool(name, scope="sources", **settings):
        directory = dest / name
        directory.mkdir(exist_ok=True)
        (directory / "config.json").write_text(json.dumps(
            dict(scope=scope, coverage="Fixture sources.", **settings)))

    def model(tool, name, filename, content):
        path = dest / tool / filename
        path.parent.mkdir(exist_ok=True)
        path.write_text(content)
        return dict(name=name, path=str(path.relative_to(root)), reason="Fixture model.")

    tool("sparse", "module")
    tool("smatch", "module")
    tool("checkpatch", strict=True, max_line_length=100, version_comparisons=[],
         disabled_checks=[dict(id=name, reason="Fixture exception.")
                          for name in ("NEW_TYPEDEFS", "AVOID_BUG", "SPDX_LICENSE_TAG")],
         macro_body_layouts=[], line_layouts=[])
    tool("csa", checkers=["core", "unix"],
         external_diagnostics=[dict(origin="kernel", reason="External headers.")])
    tool("clang-tidy", checks=["bugprone-sizeof-expression"],
         check_options=[], macro_exceptions=[], compiler_warnings=[], external_diagnostics=[])
    tool("coccicheck", skip_non_report_rules=True,
         macro_definition_errors=dict(enabled=True, reason="Macro definitions."),
         models=[model("coccicheck", "macros", "macros.h", ""),
                 model("coccicheck", "iterators", "iterators.json", "{}")])
    tool("cppcheck", enabled=["warning", "style", "performance", "portability", "information", "missingInclude"],
         inconclusive=True, check_level="normal", unused_function=dict(enabled=True, reason="Complete sample."),
         profiles=[profile("module", "src", "driver"), profile("reader", "userspace/reader", "programs"),
                   profile("writer", "userspace/writer", "programs")],
         advisories=[], unmatched_inline_advice=dict(enabled=True, reason="Inactive code."),
         omitted_system_headers=[dict(profiles=["module"], source_roots=["src"], dependency_headers=[],
                                      headers=["linux/bits.h", "linux/fs_struct.h"],
                                      reason="Kernel headers.")],
         callback_patterns=[dict(name="steps", id="constParameterCallback", file="*.c",
                                 profiles=["module"], return_type="step_rc_t",
                                 parameter_type="struct job *", registration_containers=["STEP_TABLE"],
                                 registrations=[dict(macro=m, arity=n, callback_arguments=args)
                                                for m, n, args in [("STEP", 2, [1]), ("UNDO", 3, [1, 3]),
                                                                   ("WHEN", 3, [1]), ("BOTH", 4, [1, 3])]],
                                 reason="Fixed signature, conditions and other callbacks remain blocking.")])
    return dest


@cache
def sample():
    temporary = tempfile.TemporaryDirectory(prefix="kit-settings-")
    copy_config(Path(temporary.name))
    return temporary


def load(name):
    return policy.resolve(name, Path(sample().name)).rules


def project(root=None, tool="cppcheck", rules=None):
    fixture = discover(Path(sample().name))
    resolved = policy.resolve(tool, fixture.paths.root, fixture)
    base = root or Path.cwd()
    cache = base / ".osa-k"
    return AnalysisContext(fixture, replace(resolved, root=base, rules=rules or resolved.rules),
                           resolved.verify(None), reports=Reports(cache, cache / f"{tool}.summary.log"))


def model_paths(root, tool):
    models = policy.resolve(tool, root).settings["models"]
    return {name: root / path for name, path in named_models(models).items()}


def checker(root, tool, records):
    from osa_k.execution.worker import checker_command

    ctx = AnalysisContext.create(discover(root), tool, binary=str(root / "bin" / tool))
    return checker_command(ctx, records)
