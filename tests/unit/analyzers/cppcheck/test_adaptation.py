"""Test build-context selection without compiling the module."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fixtures.project import project as sample_project, read_database
from osa_k.compilation.selection import select_commands
from osa_k.analyzers.cppcheck import adaptation


class BuildContextTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="osa-k cppcheck context ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "repo"
        self.root.mkdir()
        self.source = self.root / "src/core/selected.c"
        self.source.parent.mkdir(parents=True)
        self.source.touch()
        self.output = self.root / "result.json"

    def adapt(self, arguments, extra=()):
        project = self.root / "original.json"
        entry = {"file": str(self.source), "directory": str(self.root),
                 "arguments": arguments}
        project.write_text(json.dumps([entry, *extra]))
        before = project.read_bytes()
        commands, _ = select_commands(read_database(project), sample_project(self.root).scope,
                                      directories=[self.root / "src"])
        adaptation.adapt(adaptation.plan(commands, module=True), self.output)
        self.assertEqual(project.read_bytes(), before)
        return json.loads(self.output.read_text())

    def test_preserve_project_context_and_import_kernel_configuration(self):
        kernel = self.root.parent / "kernel/include"
        for name, content in (
            ("generated/autoconf.h", "#define CONFIG_KUNIT_MODULE 1\n#define CONFIG_SMP 1\n"),
            ("generated/uapi/linux/version.h", "#define LINUX_VERSION_CODE 459273\n"),
            ("linux/kconfig.h", "/* Included by Kbuild. */\n"),
        ):
            path = kernel / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        project_header = self.root / "src/config.h"
        project_header.touch()
        result = self.adapt(["cc", "-I", "src/include", "-I" + str(kernel),
                             "-include", str(kernel / "linux/kconfig.h"),
                             "-include", str(project_header), "-D", "SAMPLE_MODE=1",
                             "-DFEATURE_ABI_ENABLED=1U", "-U", "CONFIG_SMP",
                             "-c", str(self.source)])
        args = result[0]["arguments"]
        for value in ("-DCONFIG_KUNIT_MODULE=1", "-DLINUX_VERSION_CODE=459273",
                      "-DSAMPLE_MODE=1", "-DFEATURE_ABI_ENABLED=1U", "-UCONFIG_SMP",
                      str(self.root / "src/include"), str(project_header)):
            self.assertIn(value, args)
        self.assertLess(args.index("-DCONFIG_SMP=1"), args.index("-UCONFIG_SMP"))
        self.assertNotIn("-I" + str(kernel), args)
        self.assertNotIn(str(kernel / "linux/kconfig.h"), args)

    def test_external_non_kernel_dependencies_are_preserved(self):
        header = self.root.parent / "extra.h"
        header.write_text("#define EXTRA_FLAG 1\n")
        result = self.adapt(["cc", "-I", str(header.parent), "-include", str(header), "-c", str(self.source)])
        self.assertIn(str(header), result[0]["arguments"])
        self.assertIn(str(header.parent), result[0]["arguments"])

    def test_include_search_order_and_missing_flags(self):
        row, = self.adapt(["cc", "-idirafter", "last", "-isystemsys", "-Ilocal",
                           "-iquote", "first", "-DVALUE=2", "-U", "OLD", "-c", str(self.source)])
        args = row["arguments"]
        self.assertEqual([args[i + 1] for i, flag in enumerate(args) if flag == "-I"],
                         [str(self.root / name) for name in ("first", "local", "sys", "last")])
        for option in ("-D", "-U", "-I", "-isystem", "-include"):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, "operand"):
                self.adapt(["cc", option])

    def test_scope_and_vendor_override(self):
        others = ["src/vendor/vendor.c", "src/generated.mod.c", "userspace/extra/test.c",
                  "test/test.c", "build/test.c", "scripts/test.c"]
        (self.root / others[0]).parent.mkdir()
        (self.root / others[0]).touch()
        entries = [{"directory": str(self.root), "file": name, "command": "cc -DVALUE=1 -c " + name}
                   for name in others]
        for include in ("0", "1"):
            with self.subTest(include=include), patch.dict(os.environ, INCLUDE_VENDOR=include):
                result = self.adapt(["cc", "-c", str(self.source)], entries)
                expected = [str(self.source)]
                if include == "1":
                    expected.append(str(self.root / others[0]))
                self.assertEqual([entry["file"] for entry in result], expected)

    def test_empty_database_fails(self):
        with self.assertRaisesRegex(ValueError, "no selected C inputs"):
            adaptation.adapt([], self.output)

if __name__ == "__main__":
    unittest.main()
