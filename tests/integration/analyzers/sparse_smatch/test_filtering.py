"""Exercise sparse_smatch filtering in an isolated checkout."""

from .fixture import SparseSmatchRunnerCase


class SparseSmatchRunnerFilteringTest(SparseSmatchRunnerCase):
    def test_selected_reports_exclude_other_files_and_build_output(self):
        header = self.root / "src/core/selected.h"
        header.write_text("/* Selected header. */\n")
        self.commit_source("additional header")
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        output = "\n".join((
            "core/other.c:1: warning: unrelated before selection",
            "core/sample.c:2: warning: selected source",
            "    selected continuation",
            "core/other.c:3 other() error: unrelated after selection",
            "    unrelated continuation",
            "core/sample.c:4 sample() error: selected source again",
            "core/other.h:5: warning: unrelated header",
            "core/sampleXc:6: warning: regex lookalike",
            "././core/selected.h:7: warning: selected header",
            "  LD [M] fixture.ko",
            "  BTF [M] fixture.ko",
            "Skipping BTF generation for fixture.ko due to unavailability of vmlinux",
        ))
        for tool in ("sparse", "smatch"):
            for args in (("src/core/sample.c",), ()):
                with self.subTest(tool=tool, args=args):
                    result = self.run_driver(
                        tool, *args,
                        env=dict(self.env, FIXTURE_STDOUT=output,
                                 FIXTURE_DIAGNOSTIC=""),
                    )
                    self.assertEqual(result.returncode, 1 if tool == "smatch" else 2,
                                     result.stdout + result.stderr)
                    self.assertIn("selected source", result.stdout)
                    self.assertIn("selected source again", result.stdout)
                    self.assertIn("selected continuation", result.stdout)
                    self.assertEqual("warning: selected header" in result.stdout, not args)
                    self.assertEqual("unrelated header" in result.stdout, not args)
                    for excluded in ("unrelated before selection",
                                     "lookalike", "BTF", "fixture.ko"):
                        self.assertNotIn(excluded, result.stdout)
                    # An unselected frontend error remains visible and blocks Sparse.
                    self.assertEqual("unrelated after selection" in result.stdout,
                                     tool == "sparse")
                    self.assertIn("unrelated after selection",
                                  (self.root / f".osa-k/{tool}.log").read_text())

    def test_absolute_paths_keep_diagnostics_and_include_context_in_all_modes(self):
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        output = "\n".join((
            f"{self.source}:2: warning: selected absolute path",
            f"{self.root}/src/core/../core/sample.c:3 sample() warn: normalized path",
            "../src/core/sample.c:4: warning: cwd relative path",
            f"In file included from {self.source}:5:",
            f"{self.root}/src/include/deep.h:6: warning: included header",
            "    included continuation",
            f"{self.root}/src/vendor/vendor.h:7: warning: vendor diagnostic",
            f"{self.root}/src/core/other.c:8: warning: unrelated diagnostic",
            "    unrelated continuation",
        ))
        for tool in ("sparse", "smatch"):
            for args in ((), ("src/core/sample.c",)):
                with self.subTest(tool=tool, args=args):
                    result = self.run_driver(
                        tool, *args,
                        env=dict(self.env, FIXTURE_STDOUT=output,
                                 FIXTURE_DIAGNOSTIC=""),
                    )
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    for text in ("selected absolute path", "normalized path",
                                 "cwd relative path", "included header",
                                 "included continuation"):
                        self.assertIn(text, result.stdout)
                    self.assertNotIn("vendor diagnostic", result.stdout)
                    self.assertNotIn("unrelated", result.stdout)
                    self.assertIn(output, (self.root / f".osa-k/{tool}.log").read_text())

    def test_extra_cflags_stays_in_raw_log_only_in_all_modes(self):
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        banner = "Extra cflags: -Wno-error -fanalyzer"
        for tool in ("sparse", "smatch"):
            for args in ((), ("src/core/sample.c",)):
                with self.subTest(tool=tool, args=args):
                    result = self.run_driver(
                        tool, *args,
                        env=dict(self.env, FIXTURE_STDOUT=banner,
                                 FIXTURE_DIAGNOSTIC=""),
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("Source findings: 0", result.stdout)
                    self.assertNotIn(banner, result.stdout + result.stderr)
                    self.assertIn(banner, (self.root / f".osa-k/{tool}.log").read_text())

    def test_unrecognized_warnings_and_notes_remain_visible_in_all_modes(self):
        self.source.write_text(self.source.read_text() + "/* Changed source. */\n")
        output = "\n".join((
            "core/other.c:1: warning: unrelated diagnostic",
            "warning: no source location",
            "    explanation of the warning",
            "note: additional context",
            "Extra cflags: -Wno-error -fanalyzer",
            "    build-only continuation",
            "smatch: WARNING [coverage]: unfamiliar format",
            "warning: Extra cflags: -Wno-error is quoted in this diagnostic",
            "make[2]: warning: jobserver unavailable",
            "  CC [M] core/sample.o",
        ))
        for tool in ("sparse", "smatch"):
            for args in ((), ("src/core/sample.c",)):
                with self.subTest(tool=tool, args=args):
                    result = self.run_driver(
                        tool, *args,
                        env=dict(self.env, FIXTURE_STDOUT=output,
                                 FIXTURE_DIAGNOSTIC=""),
                    )
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    for text in ("no source location", "explanation", "additional context",
                                 "unfamiliar format", "jobserver unavailable",
                                 "warning: Extra cflags: -Wno-error is quoted in this diagnostic"):
                        self.assertIn(text, result.stdout)
                    self.assertNotIn("unrelated diagnostic", result.stdout)
                    self.assertNotIn("No diagnostics", result.stdout)
                    self.assertNotIn("CC [M]", result.stdout)
                    self.assertNotIn("build-only continuation", result.stdout)
                    self.assertNotIn("Extra cflags: -Wno-error -fanalyzer", result.stdout)
                    self.assertIn(output, (self.root / f".osa-k/{tool}.log").read_text())

    def test_unlocated_errors_fail_even_when_make_succeeds(self):
        for tool in ("sparse", "smatch"):
            message = f"{tool}: fatal error: cannot analyze input"
            result = self.run_driver(
                tool,
                env=dict(self.env, FIXTURE_DIAGNOSTIC=message),
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn(message, result.stdout)
            self.assertIn("frontend errors: 1", result.stdout)

    def test_warning_quoting_error_text_does_not_become_an_error(self):
        message = "core/sample.c:1: warning: quoted diagnostic says error: token"
        result = self.run_driver(
            "sparse", env=dict(self.env, FIXTURE_DIAGNOSTIC=message),
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(message, result.stdout)
        self.assertIn("Source findings: 1", result.stdout)
        self.assertIn("frontend errors: 0", result.stdout)

    def test_reports_link_to_log_and_commands_require_verbose(self):
        for tool in ("sparse", "smatch"):
            for option, env in (((), self.env), (("--verbose",), self.env),
                                ((), dict(self.env, V="1"))):
                result = self.run_driver(tool, *option, env=env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f"Full log: {self.root}/.osa-k/{tool}.log", result.stderr)
                self.assertEqual("CHECK=" in result.stderr, bool(option) or env.get("V") == "1")

    def test_selected_file_retains_included_header_diagnostics(self):
        output = "\n".join((
            "core/sample.c: note: in included file (through ./include/first.h):",
            "./include/deep.h:1: error: selected sparse header",
            "./include/deep.h:1:     selected sparse continuation",
            "core/other.c: note: in included file:",
            "./include/deep.h:1: error: unrelated sparse header",
            "In file included from ./include/first.h:2,",
            "                 from core/sample.c:1:",
            "./include/deep.h:3: error: selected compiler header",
            "    selected compiler continuation",
            "In file included from core/other.c:1:",
            "./include/deep.h:3: error: unrelated compiler header",
            "    unrelated compiler continuation",
        ))
        for tool in ("sparse", "smatch"):
            with self.subTest(tool=tool):
                result = self.run_driver(
                    tool, "src/core/sample.c",
                    env=dict(self.env, FIXTURE_STDOUT=output,
                             FIXTURE_DIAGNOSTIC=""),
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                for message in ("selected sparse header", "selected sparse continuation",
                                "selected compiler header", "selected compiler continuation"):
                    self.assertIn(message, result.stdout)
                selected = (self.root / f".osa-k/{tool}.selected.log").read_text()
                self.assertNotIn("unrelated", selected)
                self.assertIn("unrelated sparse header", result.stdout)
                self.assertIn("unrelated compiler header", result.stdout)

    def test_vendor_headers_are_excluded_without_hiding_project_headers(self):
        output = "\n".join((
            "core/sample.c: note: in included file:",
            "./vendor/include/vendor.h:1: warning: vendor diagnostic",
            "    vendor continuation",
            "./include/core.h:2: warning: project diagnostic",
            "    project continuation",
        ))
        for include in ("0", "1"):
            with self.subTest(include=include):
                result = self.run_driver(
                    "sparse", "src/core/sample.c",
                    env=dict(self.env, FIXTURE_STDOUT=output,
                             FIXTURE_DIAGNOSTIC="", INCLUDE_VENDOR=include),
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual("vendor diagnostic" in result.stdout, include == "1")
                self.assertEqual("vendor continuation" in result.stdout, include == "1")
                self.assertIn("project diagnostic", result.stdout)
                self.assertIn("project continuation", result.stdout)
