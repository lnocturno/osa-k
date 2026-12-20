import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from osa_k.kernel_scripts import checkpatch_script
from tests.fixtures.project import KIT

INSTALLER = KIT / "osa_k/installer.py"


class InstallerTest(unittest.TestCase):
    def test_managed_link_selects_its_build_source(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
            root = Path(home) / ".local/share/osa-k"
            src = root / "builds/sparse-sample/src"
            src.mkdir(parents=True)
            (src / "sparse").touch()
            (root / "bin").mkdir()
            (root / "bin/sparse").symlink_to(src / "sparse")

            script = runpy.run_path(str(INSTALLER))
            self.assertEqual(script["BIN"], root / "bin")
            self.assertEqual(script["source_dir"]("sparse"), src)

    def test_managed_checkpatch_belongs_to_the_running_kernel(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
            installer = runpy.run_path(str(INSTALLER))
            installer["BIN"].mkdir(parents=True)
            script = Path(home) / "sample-release/scripts/checkpatch.pl"
            script.parent.mkdir(parents=True)
            script.touch(mode=0o755)
            installer["link"]("checkpatch.pl", script)
            with patch("osa_k.kernel_scripts.os.uname") as uname:
                uname.return_value.release = "sample-release"
                self.assertEqual(checkpatch_script({}), script)
                self.assertNotEqual(checkpatch_script({"TARGET_KERNEL_RELEASE": "other-release"}), script)

    def test_install_requests_supported_cppcheck_before_linking(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
            installer = runpy.run_path(str(INSTALLER))
            log = unittest.mock.Mock()
            log.step.side_effect = RuntimeError("no matching package")
            with self.assertRaisesRegex(RuntimeError, "no matching package"):
                installer["install"](False, 1, log)
            self.assertIn("cppcheck >= 2.22", log.step.call_args.args)
            self.assertFalse(installer["BIN"].exists())

    def test_standalone_help(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = subprocess.check_output(
                [sys.executable, "-I", INSTALLER, "--help"], cwd=tmp, text=True
            )
        for action in ("install", "status", "check-updates", "rebuild"):
            self.assertIn(action, output)
