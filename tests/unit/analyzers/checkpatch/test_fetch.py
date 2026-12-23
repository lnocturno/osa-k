"""Test publication and retries without using the network or a Linux checkout."""

import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from osa_k.analyzers.checkpatch import fetch

EXPECTED_FILES = (
    "scripts/checkpatch.pl",
    "scripts/spelling.txt",
    "scripts/const_structs.checkpatch",
    "scripts/type_macros.checkpatch",
    "Documentation/dev-tools/checkpatch.rst",
)


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.parent / "checkpatch"
        self.sha = "a" * 40
        self.api = subprocess.CompletedProcess("curl", 0, self.sha)
        self.git = subprocess.CompletedProcess("git", 0, self.sha + "\trefs/heads/master\n")
        self.clock = self.enterContext(patch.object(fetch, "time")).monotonic
        self.clock.return_value = 0
        self.run = self.enterContext(patch.object(fetch.process, "run", side_effect=self.request))

    def request(self, command, *, check, timeout, **kwargs):
        self.assertTrue(check)
        self.assertGreater(timeout, 0)
        self.clock.return_value += 2
        if command[0] == "git":
            self.assertEqual(command[-2:], [fetch.REPOSITORY, fetch.MASTER])
            self.assertEqual(kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
            return self.git
        self.assertEqual(command[0], "curl")
        self.assertIn("--fail", command)
        if "--header" in command:
            self.assertIn("Accept: application/vnd.github.sha", command)
            self.assertTrue(command[-1].endswith("/commits/refs/heads/master"))
            if isinstance(self.api, Exception):
                raise self.api
            return self.api
        self.assertIn("--parallel", command)
        self.assertIn("--fail-early", command)
        self.assertIn("--retry-all-errors", command)
        self.assertEqual(command.count("--output"), len(EXPECTED_FILES))
        for name in EXPECTED_FILES:
            index = command.index(f"https://raw.githubusercontent.com/torvalds/linux/{self.sha}/{name}")
            self.assertEqual(command[index - 2], "--output")
            path = Path(command[index - 1])
            self.assertTrue(path.is_relative_to(self.parent))
            path.write_text(name)

    def test_resolve_once_and_publish_one_complete_revision(self):
        self.assertEqual(fetch.fetch("master", self.output), self.sha)
        self.assertEqual(self.run.call_count, 2)
        receipt = (self.output / "scripts/checkpatch-source.txt").read_text().splitlines()
        self.assertEqual(receipt[:3], [f"Repository: {fetch.REPOSITORY}", f"Ref: {fetch.MASTER}",
                                       "Commit: " + self.sha])
        self.assertEqual(receipt[3:], [f"{hashlib.sha256(name.encode()).hexdigest()}  {name}"
                                      for name in EXPECTED_FILES])
        for name in EXPECTED_FILES:
            path = self.output / name
            self.assertEqual(path.stat().st_mode & 0o777, 0o755 if name.endswith(".pl") else 0o644)
        with self.assertRaises(ValueError):
            fetch.fetch("master", self.output)
        self.assertEqual(self.run.call_count, 2)

    def test_pinned_revision_avoids_ref_lookup_and_symlinks_are_rejected(self):
        self.output.symlink_to(self.parent / "absent")
        with self.assertRaises(ValueError):
            fetch.fetch(self.sha, self.output)
        self.output.unlink()
        self.assertEqual(fetch.fetch(self.sha.upper(), self.output), self.sha)
        self.run.assert_called_once()

    def test_git_fallback_shares_the_original_download_budget(self):
        self.api = subprocess.CalledProcessError(22, "curl")
        self.assertEqual(fetch.fetch("master", self.output), self.sha)
        self.assertEqual([call.args[0][0] for call in self.run.call_args_list], ["curl", "git", "curl"])
        self.assertEqual([call.kwargs["timeout"] for call in self.run.call_args_list],
                         [fetch.LOOKUP_SECONDS, fetch.LOOKUP_SECONDS, fetch.FETCH_SECONDS - 4])

    def test_no_download_after_deadline(self):
        self.api = subprocess.TimeoutExpired("curl", 8)
        with (patch.object(fetch, "FETCH_SECONDS", 4),
              self.assertRaisesRegex(ValueError, "deadline expired")):
            fetch.fetch("master", self.output)
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_invalid_or_ambiguous_revision_never_downloads(self):
        for revision in ["main", "HEAD", self.sha[:-1], "../other"]:
            with self.assertRaises(ValueError):
                fetch.fetch(revision, self.output)
        self.run.assert_not_called()
        self.api.stdout *= 2
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            fetch.fetch("master", self.output)
        self.run.assert_called_once()
        self.api = subprocess.TimeoutExpired("curl", 8)
        self.git.stdout *= 2
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            fetch.fetch("master", self.output)
        self.assertEqual(self.run.call_count, 3)
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_empty_or_failed_download_cannot_publish_partial_snapshot(self):
        def empty(command, **kwargs):
            self.request(command, **kwargs)
            Path(command[command.index("--output") + 1]).write_bytes(b"")

        for failure in (empty, subprocess.CalledProcessError(1, "curl"), subprocess.TimeoutExpired("curl", 15)):
            self.run.side_effect = failure
            with self.assertRaisesRegex(ValueError, "Checkpatch fetch failed"):
                fetch.fetch(self.sha, self.output)
            self.assertEqual(list(self.parent.iterdir()), [])
