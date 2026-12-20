"""Export the complete build of this one-file C library."""

import json
import os
import sys
from pathlib import Path


def build_context():
    return {"environment": {"CC": os.getenv("CC", "cc")},
            "metadata": {"language": "C17"}}


def compile_commands(*, scope, output, log):
    if scope not in {"library", "all"}:
        raise ValueError("Unknown compilation target")
    root = Path.cwd()
    source = root / "src/library.c"
    if not source.is_file():
        raise FileNotFoundError(source)
    entry = {"directory": str(root), "file": str(source),
             "arguments": [os.environ["CC"], "-std=c17", "-c", str(source)]}
    commands = [{"target": "library", "entry": entry}]
    Path(output).write_text(json.dumps({"scope": scope, "commands": commands}))
    Path(log).write_text(f"Exported {source}\n")


if len(sys.argv) == 1:
    print(json.dumps(build_context()))
else:
    compile_commands(scope=sys.argv[1], output=sys.argv[2], log=sys.argv[3])
