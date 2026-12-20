"""Test publication and retries without using the network or a Linux checkout."""

import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from osa_k.analyzers.checkpatch import fetch


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.parent / "checkpatch"
        self.sha = "a" * 40
        self.git = self.enterContext(patch.object(subprocess, "check_output",
                                                  return_value=self.sha + "\trefs/heads/master\n"))
        self.curl = self.enterContext(patch.object(subprocess, "run", side_effect=self.download))
        self.sleep = self.enterContext(patch.object(fetch.time, "sleep"))

    def download(self, command, *, check):
        self.assertTrue(check)
        self.assertIn("--fail", command)
        self.assertIn("--retry-all-errors", command)
        path = Path(command[command.index("--output") + 1])
        self.assertIn("/" + self.sha + "/", command[-1])
        path.write_text(path.name)

    def test_resolve_once_and_publish_one_complete_revision(self):
        self.git.side_effect = [subprocess.TimeoutExpired("git", 60), self.git.return_value]
        self.assertEqual(fetch.fetch("master", self.output), self.sha)
        self.assertEqual(self.git.call_count, 2)
        self.assertEqual(self.curl.call_count, 4)
        receipt = (self.output / "scripts/checkpatch-source.txt").read_text()
        self.assertIn("Commit: " + self.sha, receipt)
        for name in fetch.FILES:
            path = self.output / name
            digest = hashlib.sha256(path.name.encode()).hexdigest()
            self.assertIn(f"{digest}  {name}", receipt)
            self.assertEqual(path.stat().st_mode & 0o777, 0o755 if name.endswith(".pl") else 0o644)
        with self.assertRaises(ValueError):
            fetch.fetch("master", self.output)
        self.assertEqual(self.git.call_count, 2)

    def test_pinned_revision_avoids_ref_lookup_and_symlinks_are_rejected(self):
        self.output.symlink_to(self.parent / "absent")
        with self.assertRaises(ValueError):
            fetch.fetch(self.sha, self.output)
        self.output.unlink()
        self.assertEqual(fetch.fetch(self.sha.upper(), self.output), self.sha)
        self.git.assert_not_called()

    def test_invalid_or_ambiguous_revision_never_downloads(self):
        self.git.return_value *= 2
        for revision in ["master", "main", "HEAD", self.sha[:-1], "../other"]:
            with self.assertRaises(ValueError):
                fetch.fetch(revision, self.output)
        self.curl.assert_not_called()
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_empty_or_failed_download_cannot_publish_partial_snapshot(self):
        def empty(command, *, check):
            self.download(command, check=check)
            if command[-1].endswith("checkpatch.rst"):
                Path(command[command.index("--output") + 1]).write_bytes(b"")

        for failure, error in [(empty, ValueError), (subprocess.CalledProcessError(1, "curl"),
                                                    subprocess.CalledProcessError)]:
            self.curl.side_effect = failure
            with self.assertRaises(error):
                fetch.fetch(self.sha, self.output)
            self.assertEqual(list(self.parent.iterdir()), [])
