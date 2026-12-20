"""Temporary sample repository and isolated driver process for regression tests."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.fixtures.project import KIT, copy_config, write_executable

GIT = shutil.which("git")


class DriverTest(unittest.TestCase):
    temporary_prefix = "osa-k-driver-"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix=self.temporary_prefix)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        (self.root / "src/core").mkdir(parents=True)
        copy_config(self.root)
        self.source = self.root / "src/core/sample.c"
        self.source.write_text("int square(int value) { return value * value; }\n")
        self.calls = self.root / "calls.jsonl"
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}",
                        FIXTURE_CALLS=str(self.calls), INCLUDE_VENDOR="0")

    def isolated_settings(self):
        return self.root / "scripts/analyzers"

    executable = staticmethod(write_executable)

    def command(self, tool):
        return [sys.executable, "-B", str(KIT / "tests/fixtures/drive.py"),
                str(self.root), str(self.isolated_settings()), tool]

    def run_driver(self, tool, *args, env=None, cwd=None, input=None):
        return subprocess.run(
            [*self.command(tool), *map(str, args)],
            cwd=cwd or self.root, env=env or self.env,
            capture_output=True, text=True, timeout=30, input=input,
        )

    def git(self, *args):
        result = subprocess.run(
            [GIT, "-c", "user.name=Fixture Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()

    def init_repository(self):
        if not GIT:
            self.skipTest("git is not installed")
        self.git("init", "-q", "--template=")
        self.commit_source("initial fixture")

    def commit_source(self, message):
        self.git("add", "src")
        self.git("commit", "-q", "-m", message)
