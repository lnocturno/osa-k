"""Exercise coccicheck driver behavior in temporary sample repositories."""

import json
import shutil
from pathlib import Path

from tests.fixtures.driver import DriverTest
from tests.fixtures.project import model_paths

SPATCH = shutil.which("spatch")
COCCI = "coccicheck"


class CoccicheckCase(DriverTest):
    temporary_prefix = "osa-k cocci [paths] "

    def setUp(self):
        super().setUp()
        model_paths(self.root, "coccicheck")["iterators"].write_text("{}\n")
        self.rules = self.root / "kernel rules"
        self.rules.mkdir()
        self.rule = self.rules / "test [a].cocci"
        self.rule.write_text("// Options: --no-includes --include-headers\n"
                             "virtual report\n@r@\n@@\nprobe(...);\n")
        self.env.update(COCCINELLE_DIR=str(self.rules), BUILD_JOBS="2")
        self.executable(self.bin / "spatch", """
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
if "--print-options-only" in args:
    import shlex
    print("options: " + shlex.join([sys.argv[0], *args]))
    sys.exit(0)
if args == ["--help"]:
    print("--jobs" if not os.environ.get("FIXTURE_OLD") else "--max")
    builtins = Path(__file__).with_name("standard.h")
    builtins.write_text("#define __init MACROANNOTATION\\n")
    print(f"--macro-file-builtins <file> (default={builtins})")
    sys.exit(0)
if args == ["--version"]:
    print("spatch version 1.3.1 compiled with Python")
    sys.exit(0)
with open(os.environ["FIXTURE_CALLS"], "a") as calls:
    calls.write(json.dumps(args) + "\\n")
if "--file-groups" in args:
    files = Path(args[args.index("--file-groups") + 1]).read_text().splitlines()
else:
    files = [arg for arg in args if arg.endswith((".c", ".h"))]
print("OSA_K_COCCI_STARTED")
for name in files:
    if name:
        print("HANDLING: " + name)
if os.environ.get("FIXTURE_STATUS"):
    # A successful last worker must not hide an earlier worker failure.
    if Path(args[args.index("--file-groups") + 1]).name == "inputs-000.txt":
        print("fixture analyzer failure", file=sys.stderr)
        sys.exit(int(os.environ["FIXTURE_STATUS"]))
if os.environ.get("FIXTURE_HIDDEN_ERROR"):
    print("An error occurred when attempting to transform some files.", file=sys.stderr)
elif os.environ.get("FIXTURE_FINDING"):
    print(os.environ["FIXTURE_FINDING"])
elif not os.environ.get("FIXTURE_EMPTY"):
    print("src/core/sample.c:1:1-5: fixture finding with literal \\\\n")
print("OSA_K_COCCI_COMPLETE")
""")

        self.init_repository()

    def init_repository(self):
        if (self.root / ".git").exists():
            self.git("add", "src")
            self.git("commit", "-q", "--allow-empty", "-m", "fixture snapshot")
        else:
            super().init_repository()

    def invocations(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def selected_files(self):
        call = self.invocations()[-1]
        directory = Path(call[call.index("--file-groups") + 1]).parent
        return [line for group in sorted(directory.glob("inputs-*.txt"))
                for line in group.read_text().splitlines() if line]
