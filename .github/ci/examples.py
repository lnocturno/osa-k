"""Exercise the published examples and read their archives through the CLI."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

OUT = Path("/out")
EXAMPLES = {
    # Project name, expected analyzers and completed units per analyzer.
    "source": ("example-source", {"checkpatch", "coccicheck"}, 1),
    "compiled": ("example-library", {"csa", "clang-tidy", "cppcheck"}, 1),
    "mixed": ("example-mixed", {"csa", "clang-tidy", "cppcheck"}, 5),
    "kbuild": ("example-module", {"sparse", "smatch"}, 1),
}


def cli(*args, status=0, record=False, **env):
    cmd = ["./osa-k", *args]
    if record:
        cmd.extend(["--format", "json"])
    result = subprocess.run(cmd, env=os.environ | env, stdout=subprocess.PIPE if record else None)
    if result.returncode != status:
        if result.stdout:
            print(result.stdout.decode(errors="replace"))
        raise RuntimeError(f"{cmd} returned {result.returncode}, expected {status}")
    if record:
        return json.loads(result.stdout)


def verify(path, project, analyzer="all", status=0):
    return cli("report", "verify", "--run", path, "--project", project, "--analyzer", analyzer,
               "--expect-status", str(status), "--require-full", "--require-coverage",
               status=status, record=True)


def check_example(name, root):
    project, tools, units = EXAMPLES[name]
    shutil.copytree(Path("examples") / name, root)
    subprocess.run(["git", "init", "-q", root], check=True)
    subprocess.run(["git", "-C", root, "add", "."], check=True)
    if name == "kbuild":
        subprocess.run(["git", "-C", root, "-c", "user.name=Example", "-c", "user.email=example@example.org",
                        "commit", "-qm", "Add example module"], check=True)
    env = {"COCCINELLE_DIR": str(root / "rules")} if name == "source" else {}
    cli("project", "validate", "--check-ops", "--root", root)
    cli("project", "probe", "--root", root, **env)
    run = OUT / name
    cli("run", "all", "--root", root, "--require-coverage", "--audit", "--run-dir", run, **env)
    records = verify(run, project)["runs"]
    if records.keys() != tools:
        raise RuntimeError(f"{name}: unexpected analyzers {list(records)}")
    for tool, data in records.items():
        coverage = data["coverage"]
        if (data["outcome"] != "clean" or coverage["selected"] != units or coverage["completed"] != units
                or coverage["failed"] or coverage["excluded"] != int(name == "mixed")):
            raise RuntimeError(f"{name}/{tool}: unexpected result {coverage}")
        with (OUT / "summary.md").open("a") as summary:
            print(f"| {name} | {tool} | {coverage['completed']}/{coverage['selected']} |", file=summary)
    cli("report", "pack", "--run", run, "--output", OUT / f"{name}.tar.zst")
    shutil.rmtree(run)
    if name == "kbuild":
        cli("report", "verify", "--run", OUT / "kbuild.tar.zst", "--require-clean-worktrees",
            "--require-full", "--require-coverage")
        if subprocess.check_output(["git", "-C", root, "status", "--porcelain"]):
            raise RuntimeError("The module build left unexpected files in the example")
    if name == "source":
        negative_checks(root, project, env)


def negative_checks(root, project, env):
    source = root / "src/limits.c"
    source.write_text(source.read_text().replace("count < 0", "count == count"))
    run = OUT / "finding"
    cli("run", "coccicheck", "--root", root, "--require-coverage", "--run-dir", run, status=1, **env)
    record = verify(run, project, "coccicheck", 1)["runs"]["coccicheck"]
    if record["outcome"] != "findings" or record["findings"] != 1:
        raise RuntimeError("The self-comparison must produce one active finding")
    cli("report", "pack", "--run", run, "--output", OUT / "finding.tar.zst")
    shutil.rmtree(run)

    run = OUT / "incomplete"
    source.write_text("/* checkpatch-suppress INVALID */\nint value;\n")
    cli("run", "checkpatch", "--root", root, "--run-dir", run, status=2)
    rejection = cli("report", "verify", "--run", run, "--expect-status", "2", status=2, record=True)
    if rejection["state"] != "incomplete" or not rejection["failures"]:
        raise RuntimeError("An invalid exception must produce an incomplete report")
    shutil.rmtree(run)


def offline():
    for name in ("source", "compiled", "mixed"):
        project, tools, _ = EXAMPLES[name]
        archive = OUT / f"{name}.tar.zst"
        if verify(archive, project)["runs"].keys() != tools:
            raise RuntimeError(f"{name}: missing or unexpected reports")
        for tool in sorted(tools):
            cli("report", "findings", "--run", archive, "--analyzer", tool, record=True)
            cli("policy", "audit", tool, "--run", archive, record=True)
    finding = OUT / "finding.tar.zst"
    verify(finding, "example-source", "coccicheck", 1)
    audit = cli("policy", "audit", "coccicheck", "--run", finding,
                "--baseline", OUT / "source.tar.zst", record=True)
    if not audit["comparison"]["changes"]:
        raise RuntimeError("Missing new diagnostic in baseline comparison")
    with tempfile.TemporaryDirectory() as temp:
        damaged = Path(temp) / "truncated.tar.zst"
        damaged.write_bytes(finding.read_bytes()[:-1])
        if cli("report", "verify", "--run", damaged, record=True, status=2)["state"] != "invalid":
            raise RuntimeError("Truncated archive was not rejected as invalid")


if __name__ == "__main__":
    if sys.argv[1:] == ["offline"]:
        offline()
    else:
        (OUT / "summary.md").write_text("| Example | Analyzer | Completed |\n|---|---|---|\n")
        for example in sys.argv[1:]:
            with tempfile.TemporaryDirectory() as work:
                check_example(example, Path(work) / example)
