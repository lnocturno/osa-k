"""Exercise checkpatch policy in an isolated checkout."""

import json
import unittest
from pathlib import Path

from .fixture import (
    CHECKPATCH,
    CheckpatchScanCase,
)


class CheckpatchScanPolicyTest(CheckpatchScanCase):
    def test_auto_fix_options_are_rejected(self):
        before = self.source.read_bytes()
        for option in ("--fix", "--fix-inplace", "--fix-inplace=1"):
            with self.subTest(option=option):
                result = self.run_driver("checkpatch", option, self.source)
                self.assertEqual(result.returncode, 2)
                self.assertIn("unrecognized arguments", result.stderr)
                self.assertEqual(self.source.read_bytes(), before)
                self.assertFalse(self.calls.exists())

    def test_native_configuration_is_generated_from_policy_and_removed(self):
        policy_path = self.isolated_settings() / "checkpatch/config.json"
        policy = json.loads(policy_path.read_text())
        policy.update(strict=False, max_line_length=120,
                      disabled_checks=[{"id": "SPACING", "reason": "Fixture exception."}])
        policy_path.write_text(json.dumps(policy))
        config_capture = self.root / "native-config.json"
        self.executable(self.bin / "checkpatch.pl", """
import json
import os
from pathlib import Path
config = Path(os.environ['CHECKPATCH_CONFIG_DIR']) / '.checkpatch.conf'
Path(os.environ['CONFIG_CAPTURE']).write_text(json.dumps({
    'path': str(config), 'contents': config.read_text()}))
print('src/core/sample.c has no obvious style problems and is ready for submission.')
print('total: 0 errors, 0 warnings, 1 lines checked')
""")
        result = self.run_driver("checkpatch", self.source,
                                  env=dict(self.env, CONFIG_CAPTURE=str(config_capture)))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        config = json.loads(config_capture.read_text())
        self.assertEqual(config["contents"].splitlines(),
                         ["--no-tree", "--show-types", "--max-line-length=120", "--ignore SPACING"])
        self.assertFalse(Path(config["path"]).exists())
        self.assertFalse((self.root / "scripts/checkpatch/.checkpatch.conf").exists())

    @unittest.skipUnless(CHECKPATCH.is_file(), "kernel checkpatch.pl is not installed")
    def test_repository_policy_overrides_caller_configuration(self):
        self.source.write_text("int sample(int value) {return value+1;}\n")
        before = self.source.read_bytes()
        (self.bin / ".checkpatch.conf").write_text("--fix-inplace\n--ignore SPACING\n")
        result = self.run_driver(
            "checkpatch", self.source, cwd=self.bin,
            env=dict(self.env, CHECKPATCH_PATH=str(CHECKPATCH.parent),
                     CHECKPATCH_CONFIG_DIR=str(self.bin)),
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[SPACING]", result.stdout)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertFalse(list(self.root.rglob("*.EXPERIMENTAL-checkpatch-fixes")))

    @unittest.skipUnless(CHECKPATCH.is_file(), "kernel checkpatch.pl is not installed")
    def test_default_policy_keeps_unrelated_diagnostics_active(self):
        self.source.write_text("typedef unsigned int fixture_counter;\n"
                               "void sample(void) {BUG();}\n")
        result = self.run_driver("checkpatch", self.source,
                                  env=dict(self.env, CHECKPATCH_PATH=str(CHECKPATCH.parent)))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn(":NEW_TYPEDEFS:", result.stdout)
        self.assertNotIn(":AVOID_BUG:", result.stdout)
        self.assertNotIn(":SPDX_LICENSE_TAG:", result.stdout)
        self.assertIn("[SPACING]", result.stdout)

    @unittest.skipUnless(CHECKPATCH.is_file(), "kernel checkpatch.pl is not installed")
    def test_scan_preserves_upstream_userspace_classification(self):
        # Linux checkpatch.pl recognizes userspace by the tools/ or scripts/ prefix.
        manifest = self.isolated_settings() / "project.json"
        project = json.loads(manifest.read_text())
        project["scopes"]["sources"].append("tools")
        manifest.write_text(json.dumps(project))
        source = self.root / "tools/sample.c"
        source.parent.mkdir()
        source.write_text("void copy(char *dst, const char *src)\n{\n\tstrcpy(dst,src);\n}\n")
        self.git("add", "tools")
        self.git("commit", "-q", "-m", "add userspace fixture")
        result = self.run_driver("checkpatch",
                                  env=dict(self.env, CHECKPATCH_PATH=str(CHECKPATCH.parent)))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = (self.root / ".osa-k/checkpatch.out").read_text()
        self.assertIn("FILE: tools/sample.c:", report)
        self.assertIn(":SPACING:", report)
        self.assertNotIn(":STRCPY:", report)

    @unittest.skipUnless(CHECKPATCH.is_file(), "kernel checkpatch.pl is not installed")
    def test_diff_vendor_scope_and_override(self):
        sources = ["src/vendor/vendor.c", "src/vendor/quoted\tname.c",
                   "src/vendor-other.c", "src/core/first_party.c"]
        for name in sources:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("int fixture(int value) {return value+1;}\n")
        self.commit_source("add mixed patch fixture")
        for include in ("0", "1"):
            result = self.run_driver(
                "checkpatch", "--base", "HEAD^",
                env=dict(self.env, CHECKPATCH_PATH=str(CHECKPATCH.parent),
                         INCLUDE_VENDOR=include),
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual("FILE: src/vendor/vendor.c:" in
                             (self.root / ".osa-k/checkpatch.out").read_text(),
                             include == "1")
            self.assertIn("FILE: src/vendor-other.c:",
                          (self.root / ".osa-k/checkpatch.out").read_text())
            self.assertIn("FILE: src/core/first_party.c:",
                          (self.root / ".osa-k/checkpatch.out").read_text())
