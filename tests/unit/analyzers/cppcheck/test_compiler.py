"""Regressions for compiler-derived Cppcheck platform and feature context."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from osa_k.compilation.command import CompileCommand
from osa_k.compilation.headers import probe_command
from osa_k.analyzers.cppcheck.compiler import CompilerContext, byte_order, features
from osa_k.analyzers.cppcheck.adaptation import adapt, plan
from tests.fixtures.project import read_database

BUILTINS = """#define __CHAR_BIT__ 8
#define __CHAR_UNSIGNED__ 1
#define __SIZEOF_SHORT__ 2
#define __SIZEOF_INT__ 4
#define __SIZEOF_LONG__ 8
#define __SIZEOF_LONG_LONG__ 8
#define __SIZEOF_FLOAT__ 4
#define __SIZEOF_DOUBLE__ 8
#define __SIZEOF_LONG_DOUBLE__ 16
#define __SIZEOF_POINTER__ 8
#define __SIZEOF_SIZE_T__ 8
#define __SIZEOF_WCHAR_T__ 2
#define __STDC_VERSION__ 201112L
"""


class CompilerContextTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.header = self.root / "owned.h"
        self.header.write_text("#define __has_attribute(x) 0\n"
                               "#if __has_attribute(alloc_size)\n#endif\n")
        self.entry = CompileCommand.parse({"directory": str(self.root), "file": "source.c",
                      "arguments": ["gcc", "-fshort-wchar", "-funsigned-char", "-std=gnu11",
                                    "-Iheaders", "-DPRIVATE=1", "-include", "config.h",
                                    "-Wp,-MMD,out.d", "-c", "source.c", "-o", "source.o"]})

    def test_linux_bitfield_selection_resolves_target_aliases(self):
        for selected, opposite in (("LITTLE", "BIG"), ("BIG", "LITTLE")):
            flags = byte_order(dict(__BYTE_ORDER__=f"__ORDER_{selected}_ENDIAN__",
                                    __ORDER_LITTLE_ENDIAN__="1234L", __ORDER_BIG_ENDIAN__="4321"))
            self.assertIn(f"-D__{selected}_ENDIAN_BITFIELD=1", flags)
            self.assertIn(f"-U__{opposite}_ENDIAN_BITFIELD", flags)
        with self.assertRaises(ValueError):
            byte_order({"__BYTE_ORDER__": "__BYTE_ORDER__"})

    def test_only_named_macros_follow_the_real_translation_unit(self):
        context = CompilerContext(self.root, [], source_macros=["API", "VERSION"])
        for index in (1, 2):
            path = self.root / f"part{index}.c"
            path.write_text(f"#define API {index}\n#define PRIVATE 4\n#define VERSION(x) x+1\n")
            action = CompileCommand.parse(dict(directory=str(self.root), file=path.name,
                                          arguments=["cc", "-MFout.d", "-MMD", "-oout.o", "-c", path.name]))
            with patch.dict("os.environ", DEPENDENCIES_OUTPUT="out.env"):
                items = context.get(action)["target_definitions"]
            self.assertFalse((self.root / "out.o").exists())
            self.assertFalse((self.root / "out.env").exists())
            self.assertCountEqual(items, [f"-DAPI={index}", "-DVERSION(x)=x+1"])
            self.assertFalse((self.root / "out.d").exists())

    def test_file_diagnostics_are_rejected_before_any_compiler_probe(self):
        path = self.root / "unit.c"
        path.write_text("#warning fixture\n#define API 1\n")
        report = self.root / "unit.c.sarif"
        report.write_bytes(b"build report")
        context = CompilerContext(self.root, [], source_macros=["API"])
        for flag in ("-fdiagnostics-format=sarif-file", "-fdiagnostics-format=json-file",
                     "-fdiagnostics-add-output=sarif", "-fdiagnostics-set-output=sarif:file=unit.c.sarif"):
            entry = CompileCommand(self.root, path, ("gcc", flag, "-c", path.name))
            with self.subTest(flag=flag), patch.object(context, "run", wraps=context.run) as probe:
                with self.assertRaisesRegex(ValueError, "diagnostic output"):
                    context.get(entry)
                probe.assert_not_called()
                self.assertEqual(report.read_bytes(), b"build report")
        for flag in ("-fdiagnostics-format=sarif-stderr", "-fdiagnostics-set-output=text:color=no"):
            entry = CompileCommand(self.root, path, ("gcc", flag, "-c", path.name))
            self.assertEqual(probe_command(entry), ["gcc", flag])

    def outputs(self, command, cwd, source, stem):
        if stem.endswith("-builtins"):
            return BUILTINS
        if stem.endswith("-features"):
            return "OSA_K_FEATURE_0 1\n"
        if stem.endswith("-version"):
            return "gcc fixture\n"
        return ""

    def test_query_preserves_abi_flags_without_build_side_effects(self):
        self.assertEqual(probe_command(self.entry),
                         ["gcc", "-fshort-wchar", "-funsigned-char", "-std=gnu11"])
        self.assertEqual(features([self.header]), [("__has_attribute", "alloc_size")])

    def test_parameters_reach_the_compiler_and_distinguish_cached_contexts(self):
        context = CompilerContext(self.root, [self.header])
        with patch.object(context, "run", side_effect=self.outputs) as run:
            for value in (0, 1, 0):
                flags = ["--param", f"asan-stack={value}", "-mavx2", "--param=unknown-option=1",
                         "-fsanitize=kernel-address", "-fasan-shadow-offset=0xdffffc0000000000"]
                args = ["gcc", *flags, "-DLOCAL=1", "-c", "source.c"]
                entry = CompileCommand.parse(dict(self.entry.as_entry(), arguments=args))
                self.assertEqual(context.get(entry)["command"], ["gcc", *flags])
            self.assertEqual(run.call_count, 8)

    def test_target_differs_from_unix64_and_feature_is_not_forced_off(self):
        context = CompilerContext(self.root, [self.header])
        with patch.object(context, "run", side_effect=self.outputs) as run:
            value = context.get(self.entry)
            context.get(self.entry)
            self.assertEqual(run.call_count, 4)
        context.save()
        self.assertEqual(value["platform"]["default-sign"], "u")
        self.assertEqual(value["platform"]["sizeof"]["wchar_t"], 2)
        self.assertEqual(value["standard"], "c11")
        self.assertIn("-D__has_attribute(x)=OSA_K_FEATURE__has_attribute_##x", value["definitions"])
        self.assertIn("-DOSA_K_FEATURE__has_attribute_alloc_size=1", value["definitions"])
        records = json.loads((self.root / "compiler-context.json").read_text())
        self.assertEqual(records[0]["features"][0]["value"], 1)
        self.assertNotIn("definitions", records[0])

    def test_incomplete_or_mixed_context_cannot_fall_back_to_host_sizes(self):
        context = CompilerContext(self.root, [self.header])
        with patch.object(context, "run", side_effect=self.outputs):
            context.get(self.entry)
        other = CompileCommand.parse(dict(self.entry.as_entry(), arguments=["other-cc", "-c", "source.c"]))
        def different(command, cwd, source, stem):
            return self.outputs(command, cwd, source, stem).replace(
                "#define __SIZEOF_WCHAR_T__ 2", "#define __SIZEOF_WCHAR_T__ 4")
        with patch.object(context, "run", side_effect=different), self.assertRaisesRegex(
                ValueError, "Mixed compiler ABIs"):
            context.get(other)
        context = CompilerContext(self.root, [self.header])
        with patch.object(context, "run", return_value=""), self.assertRaises(KeyError):
            context.get(self.entry)

    def test_derived_database_preserves_config_and_does_not_change_raw_commands(self):
        src = self.root / "src"
        src.mkdir()
        source = src / "sample.c"
        source.write_text("int value;\n")
        include = self.root / "kernel/include"
        for name, content in (("linux/kconfig.h", ""),
                              ("generated/autoconf.h", "#define CONFIG_KUNIT 1\n"),
                              ("generated/uapi/linux/version.h", "#define LINUX_VERSION_CODE 1\n")):
            header = include / name
            header.parent.mkdir(parents=True, exist_ok=True)
            header.write_text(content)
        entry = dict(self.entry.as_entry(), file=str(source))
        entry["arguments"] = ["gcc", "-I" + str(include), "-I" + str(src),
                              "-include", str(include / "linux/kconfig.h"),
                              "-DSAMPLE_FEATURE=1", "-c", str(source)]
        raw = self.root / "raw.json"
        raw.write_text(json.dumps([entry]))
        original = raw.read_bytes()
        context = CompilerContext(self.root, [self.header])
        derived = self.root / "derived.json"
        with patch.object(context, "run", side_effect=self.outputs):
            metadata = adapt(plan(read_database(raw), module=True), derived, compiler=context)
        args = json.loads(derived.read_text())[0]["arguments"]
        self.assertEqual(raw.read_bytes(), original)
        self.assertIn("-DCONFIG_KUNIT=1", args)
        self.assertIn("-DSAMPLE_FEATURE=1", args)
        self.assertIn(str(src), args)
        self.assertNotIn(str(include), args)
        self.assertIn(str(include), metadata["omitted_kernel_paths"])

    def test_compiler_failure_does_not_publish_a_successful_context(self):
        context = CompilerContext(self.root, [self.header])
        with patch.object(context, "run", side_effect=ValueError("probe failed")), \
                self.assertRaisesRegex(ValueError, "probe failed"):
            context.get(self.entry)
        self.assertFalse((self.root / "platform.xml").exists())


if __name__ == "__main__":
    unittest.main()
