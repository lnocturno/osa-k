"""Check the short on-disk policy against its fully resolved equivalent."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from jsonschema import Draft202012Validator

from osa_k.policy.resolution import describe
from tests.fixtures.project import KIT, copy_config


class CppcheckDefaultsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", "--template="], cwd=self.root, check=True)
        self.path = copy_config(self.root) / "cppcheck/config.json"
        self.schema = Draft202012Validator(json.loads((KIT / "schemas/cppcheck.schema.json").read_bytes()))
        self.config = dict(scope="sources", coverage="Project sources", enabled=["warning", "missingInclude"],
                           check_level="normal", inconclusive=False,
                           profiles=[dict(name="driver", roots=["src"], build=dict(target="driver", libraries=["gnu"])),
                                     dict(name="app", roots=["userspace/reader"], build=dict(target="programs",
                                                                                    libraries=["gnu"]))])

    def resolve(self, config):
        self.path.write_text(json.dumps(config))
        return describe("cppcheck", self.root)

    def test_explicit_and_implicit_policy_resolve_identically(self):
        self.schema.validate(self.config)
        effective = self.resolve(self.config)
        self.assertNotIn("forced_include", effective["tool_setup"]["profiles"]["driver"])
        self.assertEqual(effective["tool_setup"]["profiles"]["app"]["source_inventory"], "tracked")
        self.assertEqual(effective["tool_setup"]["profiles"]["driver"]["source_inventory"], "target")
        full = dict(self.config, advisories=[], omitted_system_headers=[], callback_patterns=[],
                    unmatched_inline_advice=dict(enabled=False, reason="Unmatched suppressions remain blocking."))
        for profile in full["profiles"]:
            profile.update(shared_headers=[])
            profile["build"].update(undefines=[], include_dirs=[])
        self.schema.validate(full)
        self.assertEqual(self.resolve(full), effective)

    def test_conditional_include_resolves_only_registered_models(self):
        include = dict(model="api", when_exists="src/api.h")
        self.config["profiles"][0]["build"]["forced_include"] = include
        with self.assertRaisesRegex(ValueError, "Unknown Cppcheck model"):
            self.resolve(self.config)
        (self.root / "model.h").touch()
        self.config["models"] = [dict(name="api", path="model.h", reason="Model the API.")]
        self.schema.validate(self.config)
        profile = self.resolve(self.config)["tool_setup"]["profiles"]["driver"]
        self.assertEqual(profile["forced_include"], dict(path="model.h", when_exists="src/api.h"))
        for condition in ("", ".", "../api.h", "/api.h", "src//api.h", "src/./api.h", "src/\0api.h"):
            with self.subTest(condition=condition):
                include["when_exists"] = condition
                self.assertFalse(self.schema.is_valid(self.config))
                with self.assertRaisesRegex(ValueError, "forced_include"):
                    self.resolve(self.config)

    def test_requested_categories_and_level_are_preserved(self):
        for enabled in (["warning", "missingInclude"], ["unusedFunction", "warning", "missingInclude"]):
            self.config["enabled"] = enabled
            self.schema.validate(self.config)
            policy = self.resolve(self.config)["configured_policy"]
            for key in ("enabled", "inconclusive", "check_level"):
                self.assertEqual(policy[key], self.config[key])

    def test_missing_include_coverage_must_be_explicit(self):
        self.config["enabled"] = ["warning"]
        self.assertFalse(self.schema.is_valid(self.config))
        with self.assertRaisesRegex(ValueError, "missingInclude"):
            self.resolve(self.config)

    def test_defaults_do_not_hide_invalid_fields(self):
        for level, fields in [
            ("policy", dict(unused_function={"enabled": True, "reason": "All callers are known."})),
            ("policy", dict(enable_unused_functions_in_full_project=True)),
            ("policy", dict(enabled=[])), ("policy", dict(enabled=["missingInclude", "all"])),
            ("policy", dict(enabled=["missingInclude", "unusedFunction", "unusedFunction"])),
            ("policy", dict(enabled=["missingInclude", "warning,unusedFunction"])),
            ("policy", dict(enabled=["missingInclude", "style", "style"])),
            ("profile", dict(name="lib/debug")), ("profile", dict(name="Lib")),
            ("policy", dict(advisories=None)), ("policy", dict(callback_paterns=[])),
            ("policy", dict(unmatched_inline_advice={"enabled": True})),
            ("profile", dict(suppressions=False)), ("profile", dict(shared_headers=[None])),
            ("build", dict(include_dirs=None)), ("build", dict(forced_include={})),
            ("build", dict(forced_include=None)),
            ("build", dict(forced_include={"path": "", "when_exists": ""})),
            ("build", dict(forced_include={"model": "api"})),
            ("build", dict(undefines="")), ("build", dict(includes=[])), ("build", dict(libraries=[])),
            ("build", dict(libraries=[" "])), ("build", dict(libraries=["lib/model.cfg"])),
            ("build", dict(libraries=[dict(model="lib", extra=True)])),
        ]:
            with self.subTest(level=level, fields=fields):
                config = deepcopy(self.config)
                row = config["profiles"][0]
                {"policy": config, "profile": row, "build": row["build"]}[level].update(fields)
                self.assertFalse(self.schema.is_valid(config))
                with self.assertRaises(ValueError):
                    self.resolve(config)
