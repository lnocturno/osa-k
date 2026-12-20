"""Keep source completion distinct from the number of compiler actions."""

from collections import Counter
from pathlib import Path
import unittest

from osa_k.analyzers.sparse_smatch.coverage import summarize
from types import SimpleNamespace
from osa_k.reporting.sources import SourceInventory


class SourcesTest(unittest.TestCase):
    def test_kbuild_skipped_paths_are_distinct_from_skipped_invocations(self):
        inventory = SourceInventory(Path("/project"))
        inventory.kbuild = [dict(module=".", announced=["a.c"], calls=[dict(file="a.c", completed=True)])]
        row = dict(state="complete", returncode=0, skipped=None, file="/project/a.c")
        vendor = dict(row, file="/project/vendor/b.c", skipped="policy exclusion")
        generated = dict(row, file="/project/a.mod.c", skipped="policy exclusion")
        ctx = SimpleNamespace(sources=inventory, root=inventory.root)
        _, result, _ = summarize(ctx, ["a.c", "inactive.c"], [row, vendor, vendor, generated],
                                 [], [], Counter({row["file"]: 1}), explicit=False)
        self.assertEqual((result.selected, result.completed, result.excluded), (1, 1, 3))
        self.assertEqual(inventory.completed, {"a.c"})
        self.assertEqual(inventory.excluded, {"vendor/b.c", "inactive.c", "a.mod.c"})

    def test_all_actions_of_a_path_must_finish(self):
        inventory = SourceInventory(Path("/project"))
        inventory.actions(["src/a.c", "/project/src/a.c", "src/b.c"], ["src/a.c", "src/b.c"],
                          ["src/b.c", "src/c.c", "/outside/other.c"])
        self.assertEqual(inventory.selected, {"src/a.c", "src/b.c"})
        self.assertEqual(inventory.completed, {"src/b.c"})
        self.assertEqual(inventory.excluded, {"src/c.c"})
