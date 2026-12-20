"""Export tracked compiler actions for the small driver fixture."""

import json
from pathlib import Path
import subprocess
import sys


def compile_commands(scope, output, log):
    root = Path.cwd()
    entries, targets = [], []
    tracked = subprocess.check_output(["git", "ls-files", "-z", "--", "*.c"], text=True)
    for name in tracked.split("\0"):
        path = root / name
        if not path.is_file():
            continue
        module = path.is_relative_to(root / "src")
        if not (module or path.is_relative_to(root / "userspace")):
            continue
        target = "driver" if module else "programs"
        if scope not in ("all", target):
            continue
        targets.append(target)
        flags = (["-D__KERNEL__", "-Isrc/include"] if module else
                 ["-Iuserspace/include", "-Isrc/include/uapi", "-isystem", "/usr/include/example"])
        entries.append(dict(file=str(path), directory=str(root),
                            arguments=["cc", "-std=c17", *flags, "-c", str(path)]))
    Path(log).write_text(f"Exported {scope}\n")
    commands = [dict(target=name, entry=row) for name, row in zip(targets, entries, strict=True)]
    Path(output).write_text(json.dumps(dict(scope=scope, commands=commands)))


compile_commands(*sys.argv[1:])
