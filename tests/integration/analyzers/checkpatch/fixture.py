"""Exercise checkpatch scan behavior in temporary sample repositories."""

import shutil

from tests.fixtures.checkpatch import stub
from tests.requirements import CHECKPATCH as CHECKPATCH
from tests.fixtures.driver import DriverTest

GIT = shutil.which("git")


CLEAN_TOTAL = "total: 0 errors, 0 warnings, 0 checks, 1 lines checked\n"
ECHO_PATCH = f"import sys\nsys.stdout.write(sys.stdin.read() + {CLEAN_TOTAL!r})\nemit()"


class CheckpatchScanCase(DriverTest):
    def setUp(self):
        super().setUp()
        self.init_repository()
        stub(self.bin, """
import json
import os
import sys

with open(os.environ["FIXTURE_CALLS"], "a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
status = int(os.environ["FIXTURE_STATUS"])
if status == 0:
    emit()
elif status == 1:
    print("ERROR:FIXTURE: fixture error")
    emit([("ERROR", "FIXTURE", "fixture error")])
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
