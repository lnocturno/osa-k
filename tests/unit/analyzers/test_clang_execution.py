"""Check slot release and cancellation in the shared Clang worker."""

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from osa_k.analyzers.clang_common.execution import invoke


class ClangWorkerTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx = Mock()
        self.child = self.ctx.process.start.return_value
        self.cancelled = Mock()
        self.cancelled.is_set.return_value = False

    def invoke(self):
        return invoke(self.ctx, ["clang"], self.root, self.root / "log", self.cancelled)

    def test_return_the_exit_code_without_sleeping_after_completion(self):
        self.child.wait.return_value = self.child.poll.return_value = 7
        self.assertEqual(self.invoke(), 7)
        self.child.wait.assert_called_once()
        self.cancelled.wait.assert_not_called()
        self.ctx.process.stop.assert_not_called()

    def test_cancellation_stops_a_running_worker_after_a_wait_timeout(self):
        def cancel(timeout):
            self.cancelled.is_set.return_value = True
            raise subprocess.TimeoutExpired("clang", timeout)

        self.child.wait.side_effect = cancel
        self.child.poll.return_value = None
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.invoke()
        self.ctx.process.stop.assert_called_once_with(self.child)
