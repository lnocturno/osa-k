"""Verify the composition of built-in drivers without loading native tools."""

from dataclasses import replace
import unittest

from osa_k.registry import ANALYZERS, register


class RegistryTest(unittest.TestCase):
    def test_duplicates_and_all_cannot_hide_a_driver(self):
        spec = ANALYZERS["csa"]
        for extra in (spec, replace(spec, name="all")):
            with self.subTest(extra=extra.name), self.assertRaises(ValueError):
                register(spec, extra)
