"""Compiler action contracts shared by project exports and external inputs."""

import json
from pathlib import Path
import tempfile
import unittest

from osa_k.compilation.selection import select_commands
from osa_k.integration.scope import Scope
from tests.fixtures.project import read_database


class CompilationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.root / "two words.c"
        self.source.touch()
        self.db = self.root / "compile_commands.json"
        self.entry = dict(directory=str(self.root), file=self.source.name)
        self.scope = Scope(self.root, dict(source_roots=["."], source_suffixes=[".c"],
                                           exclude_directories=[], exclude_files=[],
                                           extra_exclusions_env=""))

    def test_shell_and_argv_preserve_order_and_distinct_configurations(self):
        command = "cc -include 'forced file.h' -D FIRST -c 'two words.c'"
        arguments = ["cc", "-DSECOND", "-c", str(self.source)]
        self.db.write_text(json.dumps([dict(self.entry, command=command),
                                       dict(self.entry, arguments=arguments)]))
        commands, excluded = select_commands(read_database(self.db), self.scope)
        self.assertFalse(excluded)
        self.assertEqual([cmd.source for cmd in commands], [self.source, self.source])
        self.assertEqual(list(commands[0].operands())[0], ("-include", "forced file.h"))
        self.assertEqual(commands[1].as_entry()["arguments"], arguments)

    def test_compiler_parameters_are_operands_in_both_database_formats(self):
        flags = ["--param", "asan-stack=1", "-m64", "--param=asan-globals=0"]
        arguments = ["gcc", *flags, "-c", self.source.name]
        shell = "gcc --param asan-stack=1 -m64 --param=asan-globals=0 -c 'two words.c'"
        self.db.write_text(json.dumps([dict(self.entry, command=shell),
                                       dict(self.entry, arguments=arguments)]))
        commands, excluded = select_commands(read_database(self.db), self.scope)
        self.assertFalse(excluded)
        self.assertEqual(len(commands), 2)
        for command in commands:
            self.assertEqual(command.as_entry()["arguments"], arguments)
            self.assertEqual(list(command.operands()), [("--param", "asan-stack=1"), ("-m64",),
                             ("--param=asan-globals=0",), ("-c",), (self.source.name,)])

    def test_parameters_cannot_swallow_flags_or_inputs(self):
        for extra in (["--param"], ["--param", "-DVALUE=1"], ["--param", "other.c"],
                      ["--param", "name"], ["--param", "=1"], ["--param="],
                      ["--param=name="], ["--param=name==1"], ["--param=--target=x86"]):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "--param"):
                row = dict(self.entry, arguments=["gcc", "-c", self.source.name, *extra])
                self.db.write_text(json.dumps([row]))
                select_commands(read_database(self.db), self.scope)
        row = dict(self.entry, arguments=["gcc", "--param", "name=1", self.source.name, "extra.c"])
        self.db.write_text(json.dumps([row]))
        with self.assertRaisesRegex(ValueError, "exactly one compiler input"):
            select_commands(read_database(self.db), self.scope)

    def test_unusable_selected_actions_are_rejected(self):
        for arguments in (["cc"], ["cc", "-c", "other.c"], ["cc", "@options", self.source.name],
                          ["cc", "-MM", self.source.name], ["cc", "-I", self.source.name],
                          ["cc", "-c", self.source.name, "-include"]):
            self.db.write_text(json.dumps([dict(self.entry, arguments=arguments)]))
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                select_commands(read_database(self.db), self.scope)

    def test_require_the_direct_compiler_before_selection(self):
        for launcher in ("ccache", "/opt/bin/sccache", "env", "@wrapper", "-c", "CC=gcc"):
            row = dict(self.entry, arguments=[launcher, "gcc", "-c", self.source.name])
            self.db.write_text(json.dumps([dict(self.entry, command="cc a.c"), row]))
            with self.subTest(launcher=launcher), self.assertRaisesRegex(
                    ValueError, r"json\[1\]: Name the compiler directly for two words.c") as error:
                read_database(self.db)
            self.assertIn(launcher, str(error.exception))

    def test_response_operands_and_conflicting_representations_fail_on_import(self):
        for fields in (dict(arguments=["cc", "-MT", "@args", self.source.name]),
                       dict(command="cc -I @args -c 'two words.c'"),
                       dict(command="cc wrong.c", arguments=["cc", self.source.name])):
            self.db.write_text(json.dumps([dict(self.entry, **fields)]))
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                read_database(self.db)

    def test_bad_rows_identify_the_database_and_position(self):
        self.db.write_text(json.dumps([dict(self.entry, command="cc -c 'two words.c'"),
                                       dict(self.entry, command="cc -c 'unterminated")]))
        with self.assertRaisesRegex(ValueError, r"compile_commands\.json\[1\]"):
            read_database(self.db)
