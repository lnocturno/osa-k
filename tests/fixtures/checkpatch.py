"""Generate controlled native records without replacing the read-only kit."""

from pathlib import Path
import textwrap

from tests.fixtures.project import write_executable

# The bundled script runs via env perl. Intercept only the fixture's PATH.
PRELUDE = r'''
import json
from pathlib import Path
import sys

if "--version" in sys.argv:
    print("Version: fixture")
    sys.exit(0)
sys.argv.pop(0)
events = Path(next(arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--jsonl=")))
names = [a for a in sys.argv[1:] if a == "-" or not a.startswith("-")]


def emit(diagnostics=(), *, totals=None, inputs=None):
    with events.open("a") as out:
        for name in names if inputs is None else inputs:
            print(json.dumps(dict(event="input", name=name)), file=out)
            counts = dict(errors=0, warnings=0, checks=0)
            for level, rule, message in diagnostics:
                counts[level.lower() + "s"] += 1
                print(json.dumps(dict(event="diagnostic", severity=level, type=rule, message=message)), file=out)
            if totals is not False:
                print(json.dumps(dict(event="complete", lines=1, **(totals or counts))), file=out)
'''


def stub(directory, program):
    path = Path(directory) / "perl"
    write_executable(path, PRELUDE + "\n" + textwrap.dedent(program))
    return path


def diagnostic(text):
    """Split a fixture literal at the two separators before the native message."""
    level, rule, message = text.split(":", 2)
    return level, rule, message.lstrip(" ").rstrip("\n") + "\n"
