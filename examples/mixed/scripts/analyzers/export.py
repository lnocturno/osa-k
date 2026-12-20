"""Export the example Make recipes and check their object inventory."""

import json
from pathlib import Path
import shlex
import subprocess
import sys


EXPECTED = {
    "ks": {"driver.o": "shared.c", "kernel.o": "kernel.c"},
    "us": {"shared.o": "shared.c", "static.o": "shared.c", "userspace.o": "userspace.c", "vendor.o": "vendor.c"},
}


def export(scope, output, log):
    commands = []
    with log.open("w") as stream:
        for target in EXPECTED if scope == "all" else [scope]:
            plan = subprocess.run(["make", "--no-print-directory", "-Bn", target],
                                  stdout=subprocess.PIPE, stderr=stream, text=True)
            stream.write(plan.stdout)
            plan.check_returncode()
            missing = EXPECTED[target].copy()
            for line in plan.stdout.splitlines():
                args = shlex.split(line)
                source = args[args.index("-c") + 1]
                obj = args[args.index("-o") + 1]
                if obj not in missing or source != "src/" + missing.pop(obj):
                    raise ValueError(f"Unexpected {target} recipe: {line}")
                entry = dict(directory=str(Path.cwd()), file=source, arguments=args)
                commands.append(dict(target=target, entry=entry))
            if missing:
                raise ValueError(f"Missing {target} objects: {sorted(missing)}")
    output.write_text(json.dumps(dict(scope=scope, commands=commands)))


if __name__ == "__main__":
    export(sys.argv[1], *map(Path, sys.argv[2:]))
