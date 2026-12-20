"""Exercise cppcheck driver behavior in temporary sample repositories."""

import json
from pathlib import Path

from tests.fixtures.driver import DriverTest
from tests.fixtures.project import KIT

DRIVER = "cppcheck"


class CppcheckCase(DriverTest):
    temporary_prefix = "osa-k cppcheck [paths] "

    def setUp(self):
        super().setUp()
        self.source.write_text("int square(int value) { return value * value; }\n"
                               "int main(void) { return square(2); }\n")
        self.cppcheck("""
import json
import os
import sys
from pathlib import Path

with open(os.environ["FIXTURE_CALLS"], "a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
project = next(arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--project="))
entries = json.loads(Path(project).read_text())
with open(os.environ["FIXTURE_CALLS"] + ".projects", "a") as projects:
    projects.write(json.dumps(entries) + "\\n")
sources = [Path(entry["file"]) for entry in entries]
for source in sources:
    if os.environ.get('FIXTURE_MISSING_INPUT') != str(source):
        print(f'Checking {source} ...')
print(os.environ.get("FIXTURE_PROGRESS", f'{len(sources)}/{len(sources)} files checked'))
target = sources[-1]
report = next(arg.split("=", 1)[1] for arg in sys.argv
              if arg.startswith("--checkers-report="))
Path(report).write_text(os.environ.get("FIXTURE_REPORT", "No critical errors encountered.\\nYes  Fixture::check"))
if os.environ.get("FIXTURE_STATUS"):
    emit(f"{target}:1: error: fixture analyzer failure")
    sys.exit(int(os.environ["FIXTURE_STATUS"]))
if not target.exists():
    print(f"{target}:0: error: source file does not exist")
    sys.exit(2)
emit(os.environ.get("FIXTURE_DIAGNOSTIC", ""))
sys.exit(int(os.environ.get("FIXTURE_DIAGNOSTIC_EXIT", "0")))
""")

        self.init_repository()

    def cppcheck(self, body):
        body = (KIT / "tests/fixtures/cppcheck.py").read_text() + """
import os
import sys
if '--version' in sys.argv:
    print('Cppcheck 2.22.0')
    sys.exit(0)
if '--errorlist' in sys.argv:
    ids = ('constParameterPointer', 'constParameter', 'constVariablePointer',
           'knownConditionTrueFalse', 'unassignedVariable', 'uninitvar',
           'variableScope', 'identicalInnerCondition', 'missingIncludeSystem')
    default = '<results><errors>' + ''.join(f'<error id="{name}"/>' for name in ids)
    print(os.environ.get('FIXTURE_ERRORLIST', default + '</errors></results>'))
    sys.exit(0)
""" + body
        self.executable(self.bin / "cppcheck", body)

    def init_repository(self):
        if (self.root / ".git").exists():
            self.git("add", "src")
            self.git("commit", "-q", "--allow-empty", "-m", "fixture snapshot")
        else:
            super().init_repository()

    def read_log(self):
        return (self.root / ".osa-k/cppcheck.log").read_text()

    def adapted(self, index=-1):
        return json.loads(Path(str(self.calls) + ".projects").read_text().splitlines()[index])

    def project(self, *sources):
        if not (self.root / ".git").exists():
            self.init_repository()
        project = self.root / "compile_commands.json"
        project.write_text(json.dumps([
            {"directory": str(self.root), "file": str(source),
             "arguments": ["cc", "-DFIXTURE_BUILD=1", "-c", str(source)]}
            for source in sources or (self.source,)
        ]))
        return str(project)

    def userspace_sources(self):
        sources = []
        for name in ("userspace/reader/main.c", "userspace/writer/main.c"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("int main(void) { return 0; }\n")
            sources.append(path)
        header = self.root / "userspace/include/shared.h"
        header.parent.mkdir(parents=True, exist_ok=True)
        header.write_text("/* Shared userspace fixture. */\n")
        uapi = self.root / "src/include/uapi/shared.h"
        uapi.parent.mkdir(parents=True, exist_ok=True)
        uapi.write_text("/* Shared module/userspace fixture. */\n")
        self.init_repository()
        self.git("add", "userspace")
        self.git("commit", "-q", "-m", "add userspace fixture")
        return sources, header, uapi
