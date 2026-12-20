"""Check shared source policy against actual Git selection."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from osa_k.integration.scope import Scope
from tests.fixtures.project import load


class ScopeTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="osa-k scope [paths] ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.dict(os.environ, INCLUDE_VENDOR="0", SAMPLE_EXCLUDE_DIRS=""))
        self.git("init", "-q", "--template=")

    @property
    def scope(self):
        return Scope(self.root, load("checkpatch"))

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args])

    def source(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("int example(void);\n")
        self.git("add", "--", name)
        return path

    def assert_scope(self, expected):
        expected = {self.root / name for name in expected}
        self.assertEqual(set(self.scope.tracked()), expected)
        names = self.git("diff", "--cached", "--name-only", "-z", "--",
                         *self.scope.pathspecs()).split(b"\0")
        self.assertEqual({self.root / os.fsdecode(name) for name in names if name}, expected)

    def test_dependency_directories_are_literal(self):
        from osa_k.policy.schema import validate_selection

        for name in (".", "src/*", "sdk?", "../vendor"):
            rules = dict(version=1, scopes={"module": ["src"]},
                         diagnostic_dependencies=[dict(directory=name, reason="External.")])
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_selection("manifest", rules)

    def test_input_aliases_and_diagnostic_ownership_are_independent(self):
        path = self.source("src/core/api.h")
        alias = self.root / "extern.h"
        alias.symlink_to(path)
        rules = load("checkpatch")
        rules["source_roots"] = ["src/core"]
        rules["diagnostic_dependencies"] = [dict(directory="src", reason="Imported")]
        scope = Scope(self.root, rules)
        self.assertFalse(scope.includes(alias))
        self.assertTrue(scope.includes(path))
        imported = self.source("src/base.h")
        self.assertEqual(scope.diagnostic_exclusion([imported]), "Imported")
        for locations in ([imported, path], [imported, None], [], [Path("/other/base.h")]):
            self.assertIsNone(scope.diagnostic_exclusion(locations))

    def test_full_and_git_patch_scope_share_roots_and_exclusions(self):
        kept = ("src/core/file.c", "src/compat/wrapper.h", "src/core/kunit/test.c",
                "userspace/reader/cli.c", "userspace/writer/main.c", "userspace/include/uapi.h",
                "src/vendor-other.c", "src/core/name with spaces.c")
        excluded = ("src/vendor/external.c", "src/core/generated.mod.c", "build/main.c",
                    "test/main.c", "scripts/main.c", "userspace/extra/program.c", "userspace/other.c")
        for name in (*kept, *excluded):
            path = self.source(name)
            self.assertEqual(self.scope.includes(path), name in kept)
        self.assert_scope(kept)

    def test_directory_exclusions_agree_in_git_and_offline_views(self):
        names = ["src/vendor/file.c", "src/lib/src/vendor/unit.c", "src/lib/vendor/file.c"]
        for name in names:
            self.source(name)
        for selector, omitted in (({"path": "src/vendor"}, names[:1]), ({"glob": "**/src/vendor"}, names[:2])):
            with self.subTest(selector=selector):
                rules = load("checkpatch")
                rules["exclude_directories"] = [dict(selector, unless_env="", submodule=False, reason="Import")]
                scope = Scope(self.root, rules)
                offline = Scope(PurePosixPath("/"), rules, effective=scope.excluded)
                tracked = {p.relative_to(self.root).as_posix() for p in scope.tracked()}
                patch = self.git("diff", "--cached", "--name-only", "--", *scope.pathspecs())
                self.assertEqual(tracked, set(names) - set(omitted))
                self.assertEqual(set(patch.decode().splitlines()), tracked)
                self.assertFalse(scope.excludes("/outside/src/vendor/file.c"))
                for name in names:
                    self.assertEqual(offline.excludes(PurePosixPath("/") / name), name in omitted)

    def test_custom_directories_are_literal_and_match_whole_components(self):
        names = ("src/core/file.c", "src/core-other/file.c", "src/[gen]/file.h",
                 "src/g/file.h", "userspace/reader/main.c")
        for name in names:
            self.source(name)
        with patch.dict(os.environ, SAMPLE_EXCLUDE_DIRS="src/core src/[gen]"):
            self.assert_scope((names[1], names[3], names[4]))

    def test_extra_exclusions_cannot_introduce_native_wildcards(self):
        for directory in ("src/*", "src/c?re", "**/vendor", str(self.root / "src/?"),
                          str(self.root / "src/*/../core"), str(self.root / "src/?/../core")):
            with self.subTest(directory=directory), patch.dict(os.environ, SAMPLE_EXCLUDE_DIRS=directory):
                with self.assertRaisesRegex(ValueError, "SAMPLE_EXCLUDE_DIRS: expected a literal directory"):
                    Scope(self.root, load("checkpatch"))

    def test_extra_exclusions_reach_diagnostics_and_selection(self):
        self.source("src/core/nested/unit.c")
        self.source("src/generated/defs.h")
        with patch.dict(os.environ, SAMPLE_EXCLUDE_DIRS="src/core src/generated"):
            scope = self.scope
        for path in ("src/core/nested/unit.c", "src/generated/defs.h", self.root / "src/generated/defs.h"):
            self.assertTrue(scope.excludes(path))
        for path in ("generated/defs.h", "src/generated-other/defs.h", "/build/src/generated/defs.h"):
            self.assertFalse(scope.excludes(path))
        self.assertIn("src/core", scope.excluded)
        self.assertIn("src/generated", scope.excluded)
        self.assertEqual(scope.tracked(), [])

    def test_full_scan_skips_deleted_untracked_and_escaping_symlink(self):
        kept = self.source("src/kept.c")
        self.source("src/deleted.c").unlink()
        outside = self.root / "outside.c"
        outside.write_text("int unrelated(void);\n")
        alias = self.root / "src/alias.c"
        alias.symlink_to(outside)
        self.git("add", "src/alias.c")
        (self.root / "src/untracked.c").write_text("int scratch(void);\n")
        self.assertEqual(self.scope.tracked(), [kept])
        self.assertFalse(self.scope.includes(alias))


if __name__ == "__main__":
    unittest.main()
