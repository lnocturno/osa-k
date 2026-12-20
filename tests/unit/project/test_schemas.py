"""Keep editor contracts aligned with working projects and the registry."""

import json
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from osa_k import SCHEMA_VERSION
from osa_k.registry import ANALYZERS
from osa_k.project import discover
from schemas.generate import HERE, schemas
from tests.fixtures.project import CONFIG, KIT, copy_config


class SchemaTests(unittest.TestCase):
    def test_published_schemas_match_registered_tools(self):
        manifest = json.loads((HERE / "project.schema.json").read_text())
        declared = manifest["properties"]["analyzers"]["items"]["enum"]
        self.assertCountEqual(declared, ANALYZERS)
        Draft202012Validator.check_schema(manifest)
        for path, schema in schemas():
            with self.subTest(path=path):
                self.assertEqual(json.loads(path.read_text()), schema)
                Draft202012Validator.check_schema(schema)

    def test_machine_results_use_the_public_version(self):
        for path in HERE.glob("*.schema.json"):
            fields = json.loads(path.read_text()).get("properties", {})
            if "schema_version" in fields:
                with self.subTest(path=path):
                    self.assertEqual(fields["schema_version"], {"const": SCHEMA_VERSION})

    def test_cppcheck_requires_declared_targets_and_profile_bindings(self):
        directory = KIT / "examples/compiled" / CONFIG
        manifest = json.loads((directory / "project.json").read_text())
        del manifest["targets"]
        project = Draft202012Validator(json.loads((HERE / "project.schema.json").read_text()))
        self.assertFalse(project.is_valid(manifest))
        manifest["analyzers"].remove("cppcheck")
        self.assertFalse(project.is_valid(manifest))
        del manifest["ops"]
        self.assertTrue(project.is_valid(manifest))
        config = json.loads((directory / "cppcheck/config.json").read_text())
        del config["profiles"][0]["build"]["target"]
        cppcheck = Draft202012Validator(json.loads((HERE / "cppcheck.schema.json").read_text()))
        self.assertFalse(cppcheck.is_valid(config))

    def test_directory_rules_have_one_selector_and_only_literal_submodules(self):
        manifest = json.loads((KIT / "examples/source" / CONFIG / "project.json").read_text())
        validator = Draft202012Validator(json.loads((HERE / "project.schema.json").read_text()))
        for path in (None, "lib"):
            for glob in (None, "**/lib"):
                for submodule in (False, True):
                    rule = {"reason": "Imported", "submodule": submodule}
                    if path:
                        rule["path"] = path
                    if glob:
                        rule["glob"] = glob
                    with self.subTest(rule=rule):
                        valid = bool(path) != bool(glob) and not (glob and submodule)
                        self.assertEqual(validator.is_valid(dict(manifest, exclude_directories=[rule])), valid)

    def test_scope_variables_must_be_controlled_by_the_caller(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = copy_config(root) / "project.json"
        manifest = json.loads(path.read_text())
        validator = Draft202012Validator(json.loads((HERE / "project.schema.json").read_text()))
        for key in ("BUILD_JOBS", "V", "OSA_K_DIR", "PYTHONDONTWRITEBYTECODE", "VENDOR"):
            rule = dict(glob="**/vendor", reason="Imported", unless_env=f"{key}=8")
            for changes in (dict(exclude_directories=[rule]), dict(extra_exclusions_env=key)):
                with self.subTest(changes=changes):
                    data = manifest | changes
                    path.write_text(json.dumps(data))
                    self.assertEqual(validator.is_valid(data), key == "VENDOR")
                    if key == "VENDOR":
                        discover(root)
                    else:
                        with self.assertRaisesRegex(ValueError, "OSA-K controls " + key):
                            discover(root)

    def test_project_and_analyzer_configurations(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        examples = [path / CONFIG for path in (KIT / "examples").iterdir() if (path / CONFIG).is_dir()]
        tools = {path.parent.name for directory in examples for path in directory.glob("*/config.json")}
        self.assertEqual(tools, set(ANALYZERS))
        for directory in [copy_config(root), *examples]:
            for path in [directory / "project.json", *directory.glob("*/config.json")]:
                name = "project" if path.name == "project.json" else path.parent.name
                with self.subTest(path=path):
                    schema = json.loads((HERE / f"{name}.schema.json").read_text())
                    validator = Draft202012Validator(schema)
                    document = json.loads(path.read_text())
                    validator.validate(document)
                    self.assertFalse(validator.is_valid({**document, "mistyped_option": True}))
                    if name != "project":
                        del document["scope"]
                        self.assertFalse(validator.is_valid(document))

    def test_compiler_warning_can_name_one_primary_file(self):
        schema = json.loads((HERE / "clang-tidy.schema.json").read_text())
        rule = Draft202012Validator(schema["properties"]["compiler_warnings"]["items"])
        item = dict(id="clang-diagnostic-example", requires_flag="-Wexample", reason="Fixture.")
        rule.validate(item)
        rule.validate(dict(item, file="include/local.h"))
        for path in (".", "./a.c", "a//a.c", "/abs", "../a.h", None, ["a.c"]):
            self.assertFalse(rule.is_valid(dict(item, file=path)))

    def test_project_checker_includes_require_paths_and_reasons(self):
        manifest = json.loads((KIT / "examples/kbuild" / CONFIG / "project.json").read_text())
        project = Draft202012Validator(json.loads((HERE / "project.schema.json").read_text()))
        item = {"path": "models/check.h", "reason": "Fixture."}
        project.validate(dict(manifest, checker_includes=[item]))
        clang = dict(item, targets=["ks"], builtin_headers=True)
        project.validate(dict(manifest, targets={"ks": "kernel"}, clang_includes=[clang]))
        self.assertFalse(project.is_valid(dict(manifest, checker_includes=[clang])))
        for fields in (dict(targets=[]), dict(targets=["all"]), dict(builtin_headers=1), dict(unknown=True)):
            self.assertFalse(project.is_valid(dict(manifest, clang_includes=[dict(clang, **fields)])))
        project.validate(dict(manifest, checker_includes=[item, dict(
            item, path="models/extra.h", source_dirs=["src/lib", "src/tools"])]))
        for dirs in ([], "src", ["src", "src"], ["/src"], ["src/../lib"], ["src//lib"]):
            with self.subTest(dirs=dirs):
                self.assertFalse(project.is_valid(dict(manifest, checker_includes=[dict(item, source_dirs=dirs)])))
        for invalid in ([item, item], [dict(item, path="../outside.h")], [dict(item, path=".")],
                        [dict(item, when={})], [{"path": "check.h"}], [dict(item, reason="")]):
            self.assertFalse(project.is_valid(dict(manifest, checker_includes=invalid)))
