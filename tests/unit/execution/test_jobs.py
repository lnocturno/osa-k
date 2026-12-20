"""Job selection and environment propagation."""

import os
import unittest
from unittest.mock import patch

from osa_k.runtime.jobs import build_environment, resolve_jobs


class JobTests(unittest.TestCase):
    def test_precedence_and_process_limits(self):
        with patch.dict(os.environ, clear=True), patch.object(os, "process_cpu_count", return_value=3):
            self.assertEqual(resolve_jobs(), 3)
            os.environ["BUILD_JOBS"] = "5"
            self.assertEqual(resolve_jobs(), 5)
            self.assertEqual(resolve_jobs("2"), 2)
            os.environ["BUILD_JOBS"] = "0"
            with self.assertRaises(ValueError):
                resolve_jobs()

    def test_build_context_is_private_and_cannot_override_the_limit(self):
        with patch.dict(os.environ, BUILD_JOBS="7", ORIGINAL="one", V="0"):
            env = build_environment(2, {"BUILD_JOBS": "13", "ORIGINAL": "two"}, verbose=True)
            self.assertEqual((env["BUILD_JOBS"], env["ORIGINAL"], env["V"]), ("2", "two", "1"))
            self.assertEqual((os.environ["BUILD_JOBS"], os.environ["ORIGINAL"], os.environ["V"]),
                             ("7", "one", "0"))
