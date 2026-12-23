"""Compare the bundled program against pristine Linux and exercise release imports."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from osa_k.analyzers.checkpatch.native import read
from tests.fixtures.project import KIT
from tests.requirements import requires_checkpatch

BUNDLE = KIT / "vendor/checkpatch"
SCRIPTS = BUNDLE / "linux/scripts"


class Bundle(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    @requires_checkpatch("diff")
    def test_jsonl_changes_neither_checks_nor_console_output(self):
        clean = "clean.c"
        bad = "sample.c"
        (self.root / clean).write_text("int value;\n")
        source = "int badName=1; /* café */\n"
        (self.root / bad).write_text(source)
        patch = ("diff --git a/sample.c b/sample.c\n--- a/sample.c\n+++ b/sample.c\n"
                 "@@ -0,0 +1 @@\n+" + source).encode()
        target = self.root / "events"
        (self.root / ".checkpatch.conf").touch()

        def run(script, *extra):
            return subprocess.run(
                [SCRIPTS / script, "--no-tree", "--show-types", "--strict", "--ignore",
                 "SPDX_LICENSE_TAG", *extra, *args], input=stdin, cwd=self.root, capture_output=True,
                env=dict(os.environ, HOME=str(self.root), CHECKPATCH_CONFIG_DIR=str(self.root)),
                timeout=15)

        invalid = "invalid.c"
        (self.root / invalid).write_bytes(b"int value; /* caf\xe9 */\n")
        for args, stdin, status in ((["-f", clean], b"", 0), (["-f", clean, bad, clean], b"", 1),
                                    (["-f", invalid], b"", 1), (["-"], patch, 1)):
            with self.subTest(args=args):
                vanilla = run("checkpatch.pl")
                self.assertEqual(vanilla.returncode, status, vanilla.stderr)
                for extra in ([], [f"--jsonl={target}"]):
                    result = run("checkpatch-json.pl", *extra)
                    self.assertEqual(result.returncode, vanilla.returncode)
                    self.assertEqual(result.stdout, vanilla.stdout)
                    self.assertEqual(result.stderr, vanilla.stderr)
                failures = []
                entries = read(target.read_bytes(), args[1:] if not stdin else args, failures)
                self.assertEqual(failures, [])
                diagnostics = [event for entry in entries for event in entry.diagnostics]
                self.assertEqual(bool(diagnostics), bool(status))
                for event in diagnostics:
                    text = "{severity}:{type}: {message}".format(**event)
                    self.assertIn(text.encode(errors="surrogateescape"), vanilla.stdout)
                if invalid in args:
                    self.assertTrue(any("caf\udce9" in event["message"] for event in diagnostics))
                elif status:
                    self.assertTrue(any("café" in event["message"] for event in diagnostics))

    def test_import_reads_committed_blobs_and_checks_the_complete_series(self):
        bundle = shutil.copytree(BUNDLE, self.root / "bundle")
        linux = shutil.copytree(bundle / "linux", self.root / "linux")
        script = bundle / "linux/scripts/checkpatch-json.pl"
        original = script.read_bytes()

        def git(*args):
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                            *args], cwd=linux, check=True)

        def update(*args, status=0):
            proc = subprocess.run([sys.executable, bundle / "update.py", *args],
                                  cwd=self.root, capture_output=True)
            self.assertEqual(proc.returncode, status, proc.stderr)

        git("init", "-q")
        git("add", ".")
        git("commit", "-qm", "Fixture")
        git("tag", "v100.0")
        (linux / "scripts/checkpatch.pl").write_text("uncommitted")
        update("--linux", linux, "v100.0")
        self.assertIn("Ref: v100.0\n", (bundle / "SOURCE").read_text())
        self.assertEqual(script.read_bytes(), original)
        update("--check")
        script.write_text("changed")
        update("--check", status=1)
        update("--rebuild")
        self.assertEqual(script.read_bytes(), original)
        (bundle / "patches/0002-broken.patch").write_text("malformed patch\n")
        update("--linux", linux, "v100.0", status=1)
        self.assertEqual(script.read_bytes(), original)
        (bundle / "patches/0002-broken.patch").unlink()
        (bundle / "linux/scripts/spelling.txt").write_text("edited dictionary\n")
        update("--check", status=1)
        update("--rebuild", status=1)
