"""Regressions for CSA scope, compiler adaptation and independent result records."""

import concurrent.futures
import json
import os
import plistlib
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from osa_k.analyzers.clang_common.compilation import adapt as adapt_command
from osa_k.analyzers.clang_common.compilation import kernel_roots
from osa_k.compilation.selection import select_commands
from osa_k.analyzers.clang_common.execution import verify_records
from osa_k.analyzers.csa.diagnostics import classify, findings
from osa_k.analyzers.csa.driver import check, prepare
from osa_k.analyzers.csa.exceptions import (
    active_calls,
    matching_exceptions,
    source_exceptions,
)
from osa_k.compilation.command import CompileCommand
from tests.fixtures.project import (
    load,
    project,
    read_database,
    write_executable,
)


def adapt(entry):
    command = CompileCommand.parse(entry)
    command.validate()
    return adapt_command(command, project(command.directory, "csa").policy)


class CsaTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="csa-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "src/a.c"
        self.source.parent.mkdir()
        self.source.write_text("int a;\n")
        self.entry = {"directory": str(self.root), "file": str(self.source),
                      "arguments": ["gcc", "-c", "src/a.c", "-o", "src/a.o"]}
        self.database = self.root / "database.json"
        self.database.write_text(json.dumps([self.entry]))
        self.plist = self.root / "report.plist"
        self.records = self.root / "records"
        self.records.mkdir()
        self.enterContext(patch.dict(os.environ, SAMPLE_EXCLUDE_DIRS="", INCLUDE_VENDOR="0",
                                     MAKEFLAGS="", MFLAGS=""))

    def write_plist(self, diagnostics=()):
        data = {"clang_version": "test", "diagnostics": list(diagnostics),
                "files": [str(self.source)]}
        self.plist.write_bytes(plistlib.dumps(data))

    def test_successful_checker_listing_must_include_every_requested_family(self):
        clang = self.root / "clang"
        write_executable(clang, 'print("core.NullDereference\\nunix.Malloc")')
        ctx = replace(project(self.root, "csa", rules={"checkers": ["core", "unix", "nullability"]}),
                      binary=str(clang))
        with self.assertRaisesRegex(ValueError, "checker configuration is unavailable"):
            prepare(ctx, self.records, {})
        self.assertEqual((self.records / "checkers.log").read_text().splitlines(),
                         ["core.NullDereference", "unix.Malloc"])

    def test_cross_target_and_output_normalization(self):
        compiler = self.root / "aarch64-linux-gnu-gcc"
        compiler.write_text("#!/bin/sh\ntest \"$1\" = -dumpmachine && echo aarch64-linux-gnu\n")
        compiler.chmod(0o755)
        args = [str(compiler), "-MFtmp.d", "-MJtmp.json", "-c", "src/a.c", "-fsanitize=bounds-strict"]
        self.assertEqual(adapt(dict(self.entry, arguments=args))["arguments"],
                         ["--target=aarch64-linux-gnu", "src/a.c", "-fsanitize=array-bounds"])
        for flag in ("-Wp,-MMD,out.d,-DNAME=1", "-fplugin=x", "--save-temps", "-ftime-trace"):
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                adapt(dict(self.entry, arguments=args + [flag]))

    def test_adapt_preserves_defines_headers_language_and_abi(self):
        args = ["-D", "CONFIG_FOO=1", "-U", "CONFIG_BAR", "-I", "/kernel/include",
                "-isystem", "/usr/include", "-include", "/kernel/kconfig.h", "-m64",
                "-fshort-wchar", "-funsigned-char", "-std=gnu11"]
        entry = dict(self.entry, arguments=[*self.entry["arguments"], *args,
                                           "-fconserve-stack", "-fanalyzer", "-MMD", "-MF", "a.d"])
        result = adapt(entry)
        self.assertEqual(result["arguments"], ["src/a.c", *args])
        self.assertEqual(result["original"], entry["arguments"])
        self.assertEqual(len(result["removed"]), 6)

    def test_clang_records_only_recognized_sanitizer_instrumentation(self):
        groups = [["--param", "asan-stack=1"], ["--param=asan-globals=0"],
                  ["--param", "asan-instrument-allocas=1"],
                  ["--param=asan-instrumentation-with-call-threshold=10000"],
                  ["--param", "asan-kernel-mem-intrinsic-prefix=1"],
                  ["-fasan-shadow-offset=0xdffffc0000000000"]]
        keep = ["-m64", "-mavx2", "-D", "CONFIG_KASAN=1", "-fsanitize=kernel-address",
                "--param", "ssp-buffer-size=4", "--param=asan-new-option=1",
                "--param=asan-stack=2", "-fasan-shadow-offset=invalid"]
        args = [*self.entry["arguments"], *(arg for group in groups for arg in group), *keep]
        result = adapt(dict(self.entry, arguments=args))
        self.assertEqual(result["arguments"], ["src/a.c", *keep])
        self.assertEqual(result["original"], args)
        self.assertEqual([r["arguments"] for r in result["removed"]
                          if r["reason"] == "GCC sanitizer instrumentation"], groups)

    def test_builtin_headers_change_only_explicit_compiler_switches(self):
        ctx = project(self.root, "csa")
        header = dict(path="model one.h", reason="First.", builtin_headers=True)
        ctx.policy.settings["includes"] = [header, dict(path="two.h", reason="Second.")]
        command = CompileCommand.parse(self.entry)
        before = (*command.arguments, "-include", "existing.h", "-D", "-nostdinc")
        action = adapt_command(replace(command, arguments=before), ctx.policy)
        self.assertEqual(action["arguments"], ["src/a.c", "-include", "existing.h", "-D", "-nostdinc",
                                               "-include", str(self.root / "model one.h"),
                                               "-include", str(self.root / "two.h")])
        self.assertEqual([row["reason"] for row in action["added"]], ["First.", "Second."])
        with self.assertRaisesRegex(ValueError, "-nobuiltininc"):
            adapt_command(replace(command, arguments=(*before, "-nobuiltininc")), ctx.policy)
        header["builtin_headers"] = False
        action = adapt_command(replace(command, arguments=(*before, "-nostdinc")), ctx.policy)
        self.assertNotIn("-nostdlibinc", action["arguments"])

    def test_linker_arguments_are_recorded_without_disabling_warnings(self):
        flags = ["-Werror", "-Wl,-z,now", "-Wl,-z,relro", "-mavx2", "-D", "LINK=1"]
        entry = dict(self.entry, arguments=[*self.entry["arguments"], *flags])
        result = adapt(entry)
        self.assertEqual(result["original"], entry["arguments"])
        self.assertEqual(result["arguments"], ["src/a.c", "-Werror", "-mavx2", "-D", "LINK=1"])
        self.assertEqual([r["arguments"] for r in result["removed"] if r["reason"] == "linker option"],
                         [["-Wl,-z,now"], ["-Wl,-z,relro"]])

    def test_unknown_flags_reach_clang_but_indirection_and_extra_inputs_fail(self):
        entry = dict(self.entry, arguments=[*self.entry["arguments"], "-future-gcc-flag"])
        self.assertIn("-future-gcc-flag", adapt(entry)["arguments"])
        for extra in (["@args"], ["-E"], ["-Xclang", "-emit-obj"], ["other.c"], ["-include"]):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                adapt(dict(self.entry, arguments=self.entry["arguments"] + extra))

    def test_scope_includes_kunit_and_userspace_but_not_vendor(self):
        entries = []
        for name in ("src/a.c", "src/kunit/a.c", "src/vendor/a.c",
                     "src/a.mod.c", "userspace/reader/a.c"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            entries.append(dict(self.entry, file=str(path), arguments=["gcc", "-c", name]))
        self.database.write_text(json.dumps(entries))
        selected, excluded = select_commands(read_database(self.database), project(self.root, "csa").scope)
        self.assertEqual(len(selected), 3)
        self.assertEqual(len(excluded), 2)
        with patch.dict(os.environ, INCLUDE_VENDOR="1"):
            self.assertEqual(len(select_commands(read_database(self.database), project(self.root, "csa").scope)[0]), 4)

    def test_database_must_belong_to_checkout_before_exclusions(self):
        for tool in ("csa", "clang-tidy"):
            scope = project(self.root, tool).scope
            other = self.root.with_name("another-worktree") / "src/a.c"
            self.database.write_text(json.dumps([dict(self.entry, file=str(other))]))
            with self.assertRaisesRegex(ValueError, "no inputs in"):
                select_commands(read_database(self.database), scope)
            excluded = str(self.root / "src/vendor/example.c")
            self.database.write_text(json.dumps([dict(self.entry, file=excluded)]))
            selected, skipped = select_commands(read_database(self.database), scope)
            self.assertEqual((selected, [str(cmd.source) for cmd in skipped]), ([], [excluded]))

    def test_plist_and_native_diagnostic_counts_must_match(self):
        diagnostic = {"location": {"file": 0, "line": 1, "col": 4},
                      "check_name": "unix.Malloc", "description": "Double free"}
        self.write_plist([diagnostic])
        raw = f"{self.source}:1:4: warning: Double free [unix.Malloc]\n"
        self.assertEqual(len(findings(self.plist, raw, self.root)), 1)
        for text in ("", raw * 2, raw + "warning: Path diagnostic report was dropped\n",
                     raw + "fatal error: invalid source\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                findings(self.plist, text, self.root)
        self.plist.write_text("corrupt")
        with self.assertRaises(plistlib.InvalidFileException):
            findings(self.plist, raw, self.root)

    def test_kernel_scope_comes_from_the_analyzed_commands(self):
        tree = self.root / "linux"
        header = tree / "include/linux/kconfig.h"
        header.parent.mkdir(parents=True)
        header.touch()
        (tree / "Makefile").touch()
        root = self.root / "project"
        entry = dict(self.entry, arguments=["-D__KERNEL__", "-include", str(header)])
        self.assertEqual(kernel_roots(entry, root), [tree])
        self.assertEqual(kernel_roots(dict(entry, kind="userspace"), root), [])
        self.assertEqual(kernel_roots(self.entry, root), [])
        self.assertEqual(kernel_roots(entry, self.root), [])
        build = self.root / "linux-build"
        (build / "include/config").mkdir(parents=True)
        (build / "include/config/kernel.release").touch()
        (build / "Makefile").touch()
        entry["arguments"].append("-I" + str(build / "include"))
        self.assertEqual(kernel_roots(entry, root), sorted([tree, build]))

    def test_only_kernel_endpoint_findings_are_excluded(self):
        tree = self.root / "kernel"
        names = [tree / "include/a.h", self.source, self.root / "kernel-other/a.h",
                 self.root / "usr/include/a.h"]
        rows = [dict(file=str(name), checker="core.NullDereference", line=1,
                     column=1, message="Dereference of null pointer") for name in names]
        records = [{"findings": rows, "kernel_roots": [str(tree)]},
                   {"findings": [dict(rows[0])], "kernel_roots": []}]
        classify(records, load("csa"), (), self.root)
        self.assertEqual(records[1]["findings"][0]["disposition"], "active")
        self.assertEqual([row["disposition"] for row in rows],
                         ["kernel", "active", "active", "active"])
        self.assertEqual(len(records[0]["findings"]), 4)
        classify(records, dict(load("csa"), external_diagnostics=[]), (), self.root)
        self.assertTrue(all(row["disposition"] == "active" for row in rows))

    def test_source_exception_matches_only_one_checker_and_active_call(self):
        source = ("/* csa-suppress core.NullDereference ; caller retains the object */\n"
                  "read_object();\nother_call();\n")
        entries = source_exceptions(source, "src/a.c")
        finding = dict(file=str(self.root / "src/shared.h"), line=8,
                       checker="core.NullDereference", calls=[dict(file=str(self.source), line=2)])
        self.assertTrue(matching_exceptions(entries, finding, self.root))
        self.assertFalse(matching_exceptions(entries, dict(finding, checker="unix.Malloc"), self.root))
        self.assertFalse(matching_exceptions(entries, dict(finding, calls=[]), self.root))
        self.assertFalse(matching_exceptions(entries, dict(finding, calls=[
            dict(file=str(self.source), line=3)]), self.root))

    def test_returned_call_does_not_suppress_a_later_fault(self):
        def event(depth, line, file=0):
            return dict(kind="event", depth=depth, location=dict(file=file, line=line, col=1))
        files = ["src/a.c", "src/helper.h"]
        path = [event(0, 2), event(1, 10, 1), event(0, 2), event(0, 3),
                event(1, 20, 1), event(1, 22, 1)]
        calls = active_calls(dict(path=path), files, self.root)
        self.assertEqual(calls, [dict(file=str(self.source), line=3, column=1)])
        self.assertEqual(active_calls(dict(path=path + [event(0, 4)]), files, self.root), [])
        self.assertEqual(active_calls(dict(path=[dict(kind="event")]), files, self.root), [])

    def test_malformed_source_exceptions_are_not_silently_ignored(self):
        for source in ("/* csa-suppress core.NullDereference */\nf();\n",
                       "/* csa-suppress unix.* ; too broad */\nf();\n",
                       "/* csa-suppress-begin unix.Malloc ; reason */\nf();\n",
                       "/* csa-suppress-macro unix.Malloc ; reason */\nf();\n"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                source_exceptions(source, "a.c")
        self.assertEqual(source_exceptions('char *s = "csa-suppress";\n', "a.c"), [])

    def fake_clang(self, status=0, report=True):
        script = self.root / "clang"
        script.write_text(f"#!{sys.executable}\n" + f'''
import json, pathlib, plistlib, sys, time
out = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])
record = json.loads(out.with_suffix('.json').read_text())
assert record['state'] == 'started' and record['status'] is None
time.sleep(0.01)
print('analyzed ' + record['file'])
if {report!r}:
    out.write_bytes(plistlib.dumps(dict(clang_version='test', diagnostics=[], files=[])))
sys.exit({status})
''')
        script.chmod(0o755)
        return str(script)

    def test_parallel_records_have_separate_logs_and_started_marker(self):
        entry = adapt(self.entry)
        clang = self.fake_clang()
        ctx = project()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(check, ctx, i, entry, self.records, clang, [], threading.Event())
                       for i in range(4)]
            self.assertTrue(all(f.result()["state"] == "complete" for f in futures))
        verify_records(self.records, [entry] * 4, label="CSA")
        for path in self.records.glob("*.log"):
            self.assertEqual(path.read_text(), f"analyzed {self.source}\n")

    def test_exit_failure_missing_plist_and_unfinished_records_are_blocking(self):
        entry = adapt(self.entry)
        for status, report in ((7, True), (0, False)):
            with self.subTest(status=status):
                out = self.root / f"case-{status}"
                out.mkdir()
                record = check(project(), 0, entry, out, self.fake_clang(status, report), [],
                               threading.Event())
                self.assertEqual(record["state"], "failed")
                with self.assertRaises(ValueError):
                    verify_records(out, [entry], label="CSA")
        with self.assertRaises(ValueError):
            verify_records(self.records, [entry], label="CSA")
        (self.records / "00000.json").write_text(json.dumps(dict(
            entry, index=0, state="started", status=None)))
        with self.assertRaises(ValueError):
            verify_records(self.records, [entry], label="CSA")

    def test_cancelled_check_is_never_complete(self):
        cancelled = threading.Event()
        cancelled.set()
        record = check(project(), 0, adapt(self.entry), self.records, self.fake_clang(),
                       [], cancelled)
        self.assertEqual(record["state"], "failed")
        self.assertIsNone(record["status"])
        self.assertFalse((self.records / "00000.plist").exists())


if __name__ == "__main__":
    unittest.main()
