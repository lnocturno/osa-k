"""Run public commands in an isolated project with optional test executables."""

from compression import zstd
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from tests.fixtures.project import KIT, copy_config, write_executable


def validate_verification(response):
    schemas = KIT / "schemas"
    registry = Registry().with_resources(
        (path.name, Resource.from_contents(json.loads(path.read_bytes())))
        for path in schemas.glob("*.schema.json")
    )
    schema = json.loads((schemas / "report-verification.schema.json").read_bytes())
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema, registry=registry).validate(response)


def validate_report(directory):
    """Check all public evidence, including declarations without any matches."""
    for name in ("sources", "findings", "audit"):
        schema = json.loads((KIT / f"schemas/{name}.schema.json").read_bytes())
        if name == "findings":
            raw = zstd.decompress((directory / "findings.json.zst").read_bytes())
        else:
            raw = (directory / f"{name}.json").read_bytes()
        Draft202012Validator(schema).validate(json.loads(raw))


class ManagedProject(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.logs = self.root / ".osa-k"
        settings = copy_config(self.root, "settings")
        # This checkout only builds the driver unless a test adds a second target.
        path = settings / "project.json"
        project = json.loads(path.read_text())
        project["targets"] = {"driver": "kernel"}
        path.write_text(json.dumps(project))
        path = settings / "cppcheck/config.json"
        config = json.loads(path.read_text())
        config["profiles"] = config["profiles"][:1]
        path.write_text(json.dumps(config))
        source = self.root / "src/unit.c"
        source.write_text("int identity(int value) { return value; }\n")
        subprocess.run(["git", "init", "-q", "--template="], cwd=self.root, check=True)
        subprocess.run(["git", "add", "src"], cwd=self.root, check=True)
        self.database = self.root / "compile_commands.json"
        self.database.write_text(
            json.dumps(
                [
                    dict(
                        directory=str(self.root),
                        file=str(source),
                        arguments=["cc", "-c", str(source)],
                    )
                ]
            )
        )
        self.env = dict(
            PATH=f"{self.root}:{os.environ['PATH']}",
            PYTHONPATH=str(KIT),
            PYTHONDONTWRITEBYTECODE="1",
        )

    def select_compilation_tools(self):
        path = self.root / "settings/project.json"
        project = json.loads(path.read_text())
        selected = ["cppcheck", "csa", "clang-tidy"]
        for name in set(project["analyzers"]) - set(selected):
            shutil.rmtree(path.parent / name)
        project["analyzers"] = selected
        path.write_text(json.dumps(project))

    def executable(self, name, program):
        write_executable(self.root / name, program)

    def warn_on_git_status(self):
        # Permission-based fixtures cannot simulate an unreadable directory as root.
        self.executable("git", f"""
            import os, sys
            if "status" in sys.argv[1:]:
                print("warning: could not open directory 'local/'", file=sys.stderr)
            else:
                os.execv({shutil.which("git")!r}, sys.argv)
        """)

    def invoke(self, tool, *args, status=0):
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                KIT / "osa-k",
                "run",
                tool,
                "--root",
                self.root,
                "--config-dir",
                "settings",
                *args,
            ],
            cwd=KIT,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, status, result.stdout)
        return result.stdout


def reindex(directory):
    index = directory.parents[1] / "result.json"
    data = json.loads(index.read_bytes())
    entry, = [r for r in data["reports"] if r["analyzer"] == directory.name]
    entry["sha256"] = hashlib.sha256((directory / "run.json").read_bytes()).hexdigest()
    index.write_text(json.dumps(data))


def sparse_evidence(directory, status):
    """Emit the same three worker records as a single completed Kbuild action."""
    from osa_k.reporting.findings import Findings
    from osa_k.reporting.result import AnalysisResult, Coverage
    from osa_k.reporting.sources import SourceInventory
    from osa_k.runtime.files import write_record

    findings = Findings("sparse")
    if status == 1:
        findings.add(severity="warning", rule="fixture", file="unit.c", line=1, message="test")
    result = AnalysisResult.assessed("sparse", status, findings=len(findings.rows),
                                     coverage=Coverage("translation_unit", 1, 1),
                                     failures=["native failed"] if status >= 2 else [])
    sources = SourceInventory(directory)
    sources.actions(["src/unit.c"], ["src/unit.c"], [])
    sources.kbuild = [dict(module="src", announced=["src/unit.c"],
                           calls=[dict(directory="/project/src", file="src/unit.c", completed=True)])]
    sources.publish(directory, result, {"mode": "full"})
    write_record(directory / "findings.json.zst", findings.record(result))
    write_record(directory / "driver.json", result.record())
    return result.status
