"""Select file, patch and commit inputs for the native Checkpatch command."""

import shutil
import subprocess
import sys
import tempfile

from osa_k.runtime.process import required_tool

from .sources import read_sources


def patch_check(checker, command, output, effective, paths, revision=None):
    with tempfile.TemporaryFile() as patch:
        result = checker.process.run(command, stdout=patch)
        if result.returncode or not patch.tell():
            if result.returncode:
                checker.failures.append(f"Git patch generation failed with exit {result.returncode}")
            return result.returncode
        patch.seek(0)
        return checker.check(
            ["-"],
            stdin=patch,
            stdout=output,
            effective=effective,
            sources=read_sources(checker.scope, paths, revision),
            revision=revision,
        )


def commits(checker, base, output, effective):
    # Resolve Git in the same directory as the base and source inventory.
    git = [required_tool("git"), "-C", str(checker.root)]
    result = checker.process.run(
        [*git, "log", "--pretty=format:%H", base + "..HEAD"],
        stdout=subprocess.PIPE,
        check=True,
    )
    checker.inventory.select("commits", [])
    paths = checker.scope.pathspecs()
    failed = False
    for commit in result.stdout.decode().split():
        print(f"Checkpatch: commit {commit}", file=sys.stderr, flush=True)
        files = checker.process.run(
            [
                *git,
                "diff-tree",
                "--root",
                "--no-commit-id",
                "-r",
                "--raw",
                "-z",
                "--no-renames",
                commit,
                "--",
                *paths,
            ],
            stdout=subprocess.PIPE,
        )
        if files.returncode:
            checker.failures.append(f"Cannot enumerate files in {commit}")
            failed = True
            continue
        if not files.stdout:
            continue
        changes = dict(checker.scope.source_changes(files.stdout))
        checker.inventory.select("commits", changes)
        sources = [name for name, present in changes.items() if present]
        status = patch_check(
            checker,
            [*git, "format-patch", "-1", "--no-renames", "--stdout", commit, "--", *paths],
            output,
            effective,
            sources,
            revision=commit,
        )
        failed |= status != 0
    return int(failed)


def scan(checker, output, effective):
    files = [str(path.relative_to(checker.root)) for path in checker.scope.tracked()]
    checker.inventory.select("tracked", files, candidates=checker.scope.candidates)
    print(f"Checkpatch: {len(files)} files", file=sys.stderr, flush=True)
    checker.reports.show_log(output.name, "Full report")
    if not files:
        return 0
    paths = [f"./{name}" if name.startswith("-") else name for name in files]
    return checker.check(paths, stdout=output, effective=effective, cwd=checker.root)


def files(checker, arguments, output, effective):
    if "-" not in arguments:
        return checker.check(arguments, stdout=output, effective=effective)
    with tempfile.TemporaryFile() as patch:
        shutil.copyfileobj(sys.stdin.buffer, patch)
        patch.seek(0)
        return checker.check(arguments, stdin=patch, stdout=output, effective=effective)


def diff(checker, base, output, effective):
    command = ["git", "-C", str(checker.root), "diff", "--no-renames", base, "--",
               *checker.scope.pathspecs()]
    selected = checker.scope.changed(base)
    available = checker.scope.changed(base, exclusions=False)
    checker.inventory.select("changed", selected, candidates=available)
    sources = [name for name, present in selected.items() if present and (checker.root / name).is_file()]
    return int(patch_check(checker, command, output, effective, sources) != 0)
