"""Exercise checkpatch scan behavior in temporary sample repositories."""

import shutil

from tests.requirements import CHECKPATCH as CHECKPATCH
from tests.fixtures.driver import DriverTest

GIT = shutil.which("git")


CLEAN_TOTAL = "total: 0 errors, 0 warnings, 0 checks, 1 lines checked\n"
ECHO_PATCH = f"import sys\nsys.stdout.write(sys.stdin.read() + {CLEAN_TOTAL!r})"


class CheckpatchScanCase(DriverTest):
    def setUp(self):
        super().setUp()
        self.init_repository()
        self.env["CHECKPATCH_PATH"] = str(self.bin)
        self.executable(self.bin / "checkpatch.pl", """
import json
import os
import sys

with open(os.environ["FIXTURE_CALLS"], "a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
status = int(os.environ["FIXTURE_STATUS"])
if status == 0:
    for arg in sys.argv[1:]:
        if arg == "-" or not arg.startswith("-"):
            if arg != "-":
                print(arg + " has no obvious style problems and is ready for submission.")
            print("total: 0 errors, 0 warnings, 0 checks, 1 lines checked")
elif status == 1:
    print("ERROR: fixture error")
elif status == 2:
    print("fixture checker failure", file=sys.stderr)
sys.exit(status)
""")

    def add_gitlink(self, path, *, present=True):
        self.git("update-index", "--add", "--cacheinfo",
                 f"160000,{self.git('rev-parse', 'HEAD')},{path}")
        self.git("commit", "-q", "-m", "add submodule fixture")
        if present:
            (self.root / path).mkdir(parents=True)
