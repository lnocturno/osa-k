"""Check slot reuse and child ownership without relying on process ordering."""

from pathlib import Path
import os
import signal
import subprocess
import time
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from osa_k.analyzers.coccicheck.workers import Job, launch, require_pidfd
from osa_k.runtime import process


SCRIPT = """
from pathlib import Path
import sys, time
directory = Path(sys.argv[-1]).parent
index = int(Path(sys.argv[-1]).name)
if index == 0:
    deadline = time.monotonic() + 4
    while not (directory / "started").exists():
        if time.monotonic() > deadline:
            raise SystemExit(7)
        time.sleep(0.01)
elif index == 2:
    (directory / "started").touch()
"""


class WorkerScheduling(unittest.TestCase):
    def test_pidfd_restrictions_are_reported_before_spawning_workers(self):
        with patch("os.pidfd_open", side_effect=PermissionError("blocked"), create=True):
            with self.assertRaisesRegex(ValueError, "pidfd_open.*blocked"):
                require_pidfd()

    def test_third_group_releases_the_first_before_the_next_progress_tick(self):
        for interactive in (True, False):
            with self.subTest(interactive=interactive), tempfile.TemporaryDirectory() as name:
                ctx = SimpleNamespace(process=process, jobs=2)
                with patch.object(sys.stderr, "isatty", return_value=interactive), patch.dict(
                        "os.environ", TERM="xterm"):
                    indicator = process.Progress("test")
                self.assertEqual(indicator.animated, interactive)
                indicator.interval = 30
                root = Path(name)
                jobs = [Job([sys.executable, "-c", SCRIPT], root / str(i), root / f"{i}.log")
                        for i in range(3)]
                launch(ctx, jobs, indicator)
                self.assertEqual([job.status for job in jobs], [0, 0, 0])
                self.assertLessEqual(jobs[1].finished, jobs[2].started)
                self.assertLess(jobs[2].started, jobs[0].finished)

    def test_interruption_signals_every_running_group_before_escalating(self):
        script = ("import pathlib, signal, sys, time\n"
                  "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                  "pathlib.Path(sys.argv[-1]).touch()\n"
                  "time.sleep(30)\n")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        jobs = [Job([sys.executable, "-c", script], root / str(i), root / f"{i}.log") for i in range(8)]
        children = []

        def interrupt(selector, pending, indicator, deadline):
            children.extend(pending)
            limit = time.monotonic() + 5
            while not all(job.group.exists() for job in jobs):
                self.assertLess(time.monotonic(), limit)
                time.sleep(0.01)
            raise KeyboardInterrupt

        ctx = SimpleNamespace(process=process, jobs=len(jobs))
        with (patch("osa_k.analyzers.coccicheck.workers.reap", side_effect=interrupt),
              patch("os.killpg", wraps=os.killpg) as kill,
              self.assertRaises(KeyboardInterrupt)):
            launch(ctx, jobs, process.Progress("test"))
        self.assertEqual(len(children), len(jobs))
        for index, sig in enumerate((signal.SIGTERM, signal.SIGKILL)):
            calls = kill.call_args_list[index * len(jobs):(index + 1) * len(jobs)]
            self.assertCountEqual([call.args for call in calls], [(child.pid, sig) for child in children])
        self.assertTrue(all(child.returncode == -signal.SIGKILL for child in children))

    def test_launch_error_reaps_owned_children_only(self):
        with tempfile.TemporaryDirectory() as name, subprocess.Popen([sys.executable, "-c", "pass"]) as other:
            root = Path(name)
            children = []
            start = process.start

            def track(*args, **kwargs):
                child = start(*args, **kwargs)
                children.append(child)
                return child

            jobs = [Job([sys.executable, "-c", SCRIPT], root / "0", root / "first"),
                    Job([str(root / "absent")], root / "1", root / "second")]
            with patch.object(process, "start", side_effect=track), self.assertRaises(FileNotFoundError):
                launch(SimpleNamespace(process=process, jobs=2), jobs, process.Progress("test"))
            self.assertIsNotNone(children[0].returncode)
            self.assertEqual(other.wait(), 0)
