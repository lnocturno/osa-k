"""Keep omitted-header advice tied to exact, reviewed include sites."""

from contextlib import ExitStack
import hashlib
import os
import tempfile
from unittest.mock import patch
import unittest
from pathlib import Path

from osa_k.compilation.command import CompileCommand
from osa_k.compilation.headers import HeaderSearch
from tests.fixtures.cppcheck import classify as diagnostics
from tests.fixtures.project import load, project
from osa_k.analyzers.cppcheck.system_headers import (
    HeaderCopies,
    dependency_advice,
    external_advisories,
    include_advice,
    matches_include,
    verify_external_advice,
)


class HeaderAdviceTest(unittest.TestCase):
    def test_include_advice_keeps_overlaps_in_order_and_rejects_other_sites(self):
        with tempfile.TemporaryDirectory() as temporary:
            ctx = project(Path(temporary))
            rule = dict(file="input.c", line=3, id="missingIncludeSystem", header="stdio.h")
            sites = [dict(rule, reason="first"), dict(rule, reason="different header", header="other.h"),
                     dict(rule, reason="last")]
            result = dict(advisory_rules=sites, profile="app", batch=1, build_target="us")
            text = "".join(f"{site}: information: Include file: <stdio.h> not found. [missingIncludeSystem]\n"
                           for site in ("input.c:3", "input.c:4", "other.c:3"))
            _, _, failures, _, _ = diagnostics(ctx, text, sites, result=result)
            self.assertEqual(len(failures), 2)
            self.assertEqual([row["matches"] for row in ctx.findings.rows],
                             [["advisory/app/1/0", "advisory/app/1/2"], [], []])

    def test_external_advice_requires_one_shared_sdk_and_all_locations(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root, sdk, other = (base / name for name in ("project", "installed", "shadow"))
        for directory in (root, sdk, other):
            directory.mkdir()
            (directory / "api.h").write_text("/* SDK */")
        source = root / "main.c"
        source.touch()
        rule = dict(id="unusedFunction", profiles=["app"], dependency_header="api.h", reason="SDK")
        ctx = project(root, rules=dict(load("cppcheck"), advisories=[rule]))

        def bind(*directories, profile="app", extra=()):
            commands = [CompileCommand(root, source, ("cc", "-I", str(d), "-c", str(source)), index)
                        for index, d in enumerate(directories)]
            return list(external_advisories(ctx, profile, commands, extra, {}, {}))

        self.assertFalse(bind(sdk, other))
        self.assertFalse(bind(sdk, root))
        self.assertFalse(bind(sdk, extra=["-I" + str(other)]))
        self.assertFalse(bind(sdk, profile="different"))
        self.assertFalse(bind(root))
        header = sdk / "api.h"
        rules = bind(sdk, sdk)
        self.assertEqual(len(rules), 1)
        self.assertIn(header, ctx.header_search.digests)
        text = (f"{header}:1: style: helper [unusedFunction]\n"
                f"{header}:2: style: consumer [unusedFunction]\n"
                f"{source}:3: note: caller\n"
                f"{header}:4: error: failure [unusedFunction]\n"
                f"{source}:5: style: local [unusedFunction]\n"
                f"{other}/api.h:6: style: other [unusedFunction]\n")
        result = dict(advisory_rules=rules, profile="app", batch=1, build_target="us")
        diagnostics(ctx, text, rules, result=result)
        rows = ctx.findings.rows
        self.assertEqual([row["suppressed"] for row in rows], [True, False, False, False, False])
        self.assertEqual(rows[0]["matches"], ["advisories/0"])
        self.assertEqual(rows[0]["external_file"], str(header))
        self.assertEqual(ctx.findings.declarations["advisories/0"]["dependency_header"], "api.h")
        snapshot = dict(findings=rows, declarations=ctx.findings.declarations)
        policy = dict(configured_policy=ctx.rules)
        evidence = dict(input_sha256={f"header/{header}": ctx.header_search.digests[header]})
        verify_external_advice(evidence, snapshot, policy)
        with self.assertRaises(ValueError):
            verify_external_advice(dict(input_sha256={}), snapshot, policy)
        rows[0]["action"]["profile"] = "other"
        with self.assertRaises(ValueError):
            verify_external_advice(evidence, snapshot, policy)

    def test_header_staging_is_lazy_and_retries_outside_the_project(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "project"
            (root / "build").mkdir(parents=True)
            header = base / "vendor.h"
            header.write_bytes(b"/* SDK */")
            digests = {header: hashlib.sha256(header.read_bytes()).hexdigest()}
            allocate = tempfile.TemporaryDirectory
            attempts = []

            def create(*, prefix, dir):
                attempts.append(dir)
                if len(attempts) == 1:
                    raise PermissionError("read-only")
                return allocate(prefix=prefix, dir=base)

            with patch.object(tempfile, "gettempdir", return_value=str(root / "build")), \
                    patch.object(tempfile, "TemporaryDirectory", side_effect=create) as mkdir:
                with ExitStack() as stack:
                    copies = HeaderCopies(root, stack, digests)
                    mkdir.assert_not_called()
                    overlay = copies.stage(base, {header.name: header})
                    self.assertEqual(attempts, [Path("/tmp").resolve(), Path("/var/tmp").resolve()])
                    self.assertEqual((overlay / header.name).read_bytes(), header.read_bytes())
                    self.assertFalse(overlay.is_relative_to(root))
                self.assertFalse(overlay.exists())
                mkdir.side_effect = PermissionError("read-only")
                with ExitStack() as stack, self.assertRaisesRegex(ValueError, "outside the project"):
                    HeaderCopies(root, stack, digests).stage(base, {header.name: header})

    def test_implicit_search_and_symlinks_preserve_the_native_spelling(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root, external, links = (base / name for name in ("project", "installed", "links"))
            for folder in (root, external, links):
                folder.mkdir()
            source = root / "input.c"
            source.touch()
            header = external / "vendor.h"
            header.write_text("#include <stdio.h>\n")
            (links / header.name).symlink_to(header)
            policy = dict(omitted_system_headers=[dict(source_roots=["."], headers=["stdio.h"],
                          dependency_headers=[header.name], reason="Reviewed include")])
            for implicit in (True, False):
                flags = [] if implicit else ["-I", str(links)]
                action = CompileCommand.parse(dict(directory=str(root), file=str(source),
                                                   arguments=["cc", *flags, "-c", str(source)]))
                overlays = {}
                with patch.dict(os.environ, CPATH=str(external)):
                    sites, copies = dependency_advice(root, [action], ["."], policy["omitted_system_headers"], HeaderSearch(),
                                                      self.enterContext(ExitStack()), overlays)
                rule, = sites
                self.assertEqual(rule["file"], str(header))
                ctx = project(root)
                result = dict(advisory_rules=sites, profile="app", batch=1,
                              build_target="us", dependency_files=copies)
                native, = rule["native_files"]
                text = (f"{native}:1: information: Include file: <stdio.h> not found. [missingIncludeSystem]\n"
                        f"{native}:1: warning: new warning [example]\n")
                diagnostics(ctx, text, sites, result=result)
                reviewed, active = ctx.findings.rows
                self.assertTrue(reviewed["suppressed"])
                self.assertFalse(active["suppressed"])
                self.assertEqual(active["external_file"], str(header))
                self.assertIsNone(active["file"])
                if implicit:
                    directory, = overlays[action]
                    self.assertEqual((directory / header.name).read_bytes(), header.read_bytes())
                    self.assertNotEqual(directory, external)
                else:
                    self.assertFalse(overlays)
                    self.assertEqual(native, str(links / header.name))

    def test_note_locations_use_original_dependency_paths_across_batches(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            contexts = []
            for batch in (1, 2):
                ctx = project(root)
                copy = f"{root}/build/batch-{batch}/vendor.h"
                result = dict(advisory_rules=[], profile="app", batch=batch, build_target="us",
                              dependency_files={copy: "/sdk/vendor.h"})
                text = f"src/unit.c:1: warning: example [example]\n{copy}:3: note: value"
                diagnostics(ctx, text, result=result)
                contexts.append(ctx.findings.rows[0]["context"])
            self.assertEqual(contexts, [["/sdk/vendor.h:3: note: value"]] * 2)

    def test_kernel_header_policy_keeps_unknown_headers_blocking(self):
        policy = load("cppcheck")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src/compat/linux/sample.c"
            source.parent.mkdir(parents=True)
            source.write_text('#include <linux/bits.h>\n'
                              '#include <linux/misspelled_bits.h>\n'
                              '#include "linux/bits.h"\n'
                              '#include <linux/fs_struct.h>\n'
                              '#include <linux/misspelled_fs_struct.h>\n'
                              '#include "linux/fs_struct.h"\n')
            rules = include_advice(root, [source], policy["omitted_system_headers"])
            self.assertEqual([(r["file"], r["line"], r["header"]) for r in rules],
                             [("src/compat/linux/sample.c", 1, "linux/bits.h"),
                              ("src/compat/linux/sample.c", 4, "linux/fs_struct.h")])
            self.assertTrue(matches_include(rules[0], "src/compat/linux/sample.c", 1,
                                            "Include file: <linux/bits.h> not found."))
            self.assertFalse(matches_include(rules[0], "src/compat/linux/sample.c", 1,
                                             "Include file: <linux/misspelled_bits.h> not found."))
            self.assertTrue(matches_include(rules[1], "src/compat/linux/sample.c", 4,
                                            "Include file: <linux/fs_struct.h> not found."))
            self.assertFalse(matches_include(
                rules[1], "src/compat/linux/sample.c", 4,
                "Include file: <linux/misspelled_fs_struct.h> not found."))
            cli = root / "userspace/reader/sample.c"
            cli.parent.mkdir(parents=True)
            cli.write_text('#include <linux/bits.h>\n#include <linux/fs_struct.h>\n')
            self.assertEqual(include_advice(root, [cli], policy["omitted_system_headers"]), [])

    def test_exact_site_name_and_angle_brackets_are_required(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src/sample.c"
            source.parent.mkdir()
            source.write_text('#include <linux/types.h>\n#include "linux/types.h"\n'
                              '#include <linux/misspelled_types.h>\n')
            policy = {"omitted_system_headers": [{"source_roots": ["src"],
                       "headers": ["linux/types.h"], "dependency_headers": [],
                       "reason": "Kernel model."}]}
            rules = include_advice(root, [source], policy["omitted_system_headers"])
            self.assertEqual(len(rules), 1)
            rule = rules[0]
            self.assertEqual((rule["file"], rule["line"]), ("src/sample.c", 1))
            text = "Include file: <linux/types.h> not found."
            self.assertTrue(matches_include(rule, "src/sample.c", 1, text))
            self.assertFalse(matches_include(rule, "src/sample.c", 2, text))
            self.assertFalse(matches_include(rule, "userspace/sample.c", 1, text))
            self.assertFalse(matches_include(rule, "src/sample.c", 1,
                                            text.replace("types.h", "misspelled_types.h")))
            source.write_text("/* Moved include. */\n" + source.read_text())
            self.assertEqual(include_advice(root, [source], policy["omitted_system_headers"])[0]["line"], 2)

    def test_dependency_advice_follows_each_command_in_one_program(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = base / "project"
        roots = ["userspace/reader", "userspace/writer"]
        group = dict(source_roots=roots[:1], headers=["absent.h"],
                     dependency_headers=["sdk/api.h"], reason="Reader SDK")

        def command(name, sdk):
            folder = base / sdk
            header = folder / "sdk/api.h"
            header.parent.mkdir(parents=True, exist_ok=True)
            header.write_text("#include <absent.h>\n")
            source = root / name / "main.c"
            source.parent.mkdir(parents=True, exist_ok=True)
            source.touch()
            return CompileCommand(root, source, ("cc", "-I", str(folder), "-c", str(source)))

        def advice(*commands):
            with ExitStack() as stack:
                rules, _ = dependency_advice(root, commands, roots, [group], HeaderSearch(), stack, {})
                return [item["file"] for item in rules]

        reader = command(roots[0], "reader")
        writer = command(roots[1], "writer")
        shared = command(roots[1], "reader")
        self.assertEqual(advice(writer), [])
        self.assertEqual(advice(reader, writer), [str(base / "reader/sdk/api.h")])
        self.assertEqual(advice(shared, reader), [])
        self.assertEqual(advice(reader, shared), [])

    def test_shared_sdk_permissions_follow_the_file_and_search_order(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = base / "project"
        sdk = base / "ext/sdk"
        sdk.mkdir(parents=True)
        header = sdk / "api.h"
        header.write_text("#include <absent.h>\n#include <other.h>\n")
        roots = ["userspace/reader", "userspace/writer"]
        reader_rule = dict(source_roots=roots[:1], headers=["absent.h", "other.h"],
                           dependency_headers=["sdk/api.h"], reason="Reader SDK")
        writer_rule = dict(source_roots=roots[1:], headers=["absent.h"],
                           dependency_headers=["api.h"], reason="Writer SDK")

        def command(name, *dirs, quotes=()):
            source = root / name / "main.c"
            source.parent.mkdir(parents=True, exist_ok=True)
            source.touch()
            flags = [f"-I{d}" for d in dirs]
            for directory in quotes:
                flags.extend(("-iquote", str(directory)))
            return CompileCommand(root, source, ("cc", "-nostdinc", *flags, "-c", str(source)))

        def advice(commands, *rules):
            with ExitStack() as stack:
                sites, _ = dependency_advice(root, commands, roots, rules, HeaderSearch(), stack, {})
                return {site["header"] for site in sites}

        reader = command(roots[0], sdk.parent)
        quoted = command(roots[1], quotes=[sdk])
        for writer in (command(roots[1], sdk), quoted):
            for commands in ((reader, writer), (writer, reader)):
                with self.subTest(commands=commands):
                    self.assertEqual(advice(commands, reader_rule), set())
                    self.assertEqual(advice(commands, writer_rule), set())
                    self.assertEqual(advice(commands, reader_rule, writer_rule), {"absent.h"})

        # A reviewed quote-only SDK cannot replace a required angle header.
        search = HeaderSearch()
        self.assertIsNone(search.find(quoted, "api.h"))
        search.required[quoted] = {"api.h"}
        with ExitStack() as stack, self.assertRaisesRegex(ValueError, "Required header disappeared"):
            dependency_advice(root, [quoted], roots, [writer_rule], search, stack, {})

        # An earlier -I can hide the shared file even when the SDK directory is present.
        local = base / "local"
        local.mkdir()
        (local / "api.h").touch()
        self.assertEqual(advice([reader, command(roots[1], local, sdk)], reader_rule), {"absent.h", "other.h"})
        self.assertEqual(advice([reader, command(roots[1], sdk, local)], reader_rule), set())
        # A shadow has to hide the shared file in both search orders.
        hidden = command(roots[1], quotes=[local, sdk])
        self.assertEqual(advice([reader, hidden], reader_rule), {"absent.h", "other.h"})
        self.assertEqual(advice([reader, hidden], reader_rule, writer_rule), {"absent.h", "other.h"})
        for angle, quote in ((local, sdk), (sdk, local)):
            mixed = command(roots[1], angle, quotes=[quote])
            self.assertEqual(advice([reader, mixed], reader_rule), set())
            with self.assertRaisesRegex(ValueError, "Conflicting compiler and Cppcheck headers"):
                advice([reader, mixed], reader_rule, writer_rule)
        link = base / "link"
        link.symlink_to(sdk)
        self.assertEqual(advice([reader, command(roots[1], link)], reader_rule), set())

    def test_dependency_advice_resolves_exact_external_headers_per_userspace_context(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "project"
            root.mkdir()
            installed = base / "include path"
            header = installed / "netlink/netlink.h"
            header.parent.mkdir(parents=True)
            header.write_text('#include <stdio.h>\n#include <unknown.h>\n'
                              '#include "stdio.h"\n')
            other = header.with_name("other.h")
            other.write_text('#include <stdio.h>\n')
            source = root / "userspace/reader/main.c"
            source.parent.mkdir(parents=True)
            source.write_text('#include <stdio.h>\n')
            policy = {"omitted_system_headers": [{
                "source_roots": ["userspace/reader", "userspace/writer"],
                "dependency_headers": ["netlink/netlink.h"], "headers": ["stdio.h"],
                "reason": "Reviewed dependency include."}]}
            def advice(profile="userspace/reader", args=()):
                command = CompileCommand.parse(entry)
                with ExitStack() as stack:
                    sites, _ = dependency_advice(root, [command, command], [profile], policy["omitted_system_headers"], HeaderSearch(),
                                                 stack, {}, args)
                return sites

            entry = {"directory": str(root), "file": str(source),
                     "arguments": ["cc", "-I", str(installed), "-c", str(source)]}
            rules = advice()
            self.assertEqual(len(rules), 1)
            rule = rules[0]
            self.assertEqual((rule["file"], rule["line"]), (str(header), 1))
            self.assertEqual(rule["dependency_header"], "netlink/netlink.h")
            self.assertTrue(matches_include(rule, str(header), 1,
                                           "Include file: <stdio.h> not found."))
            self.assertFalse(matches_include(rule, str(other), 1,
                                            "Include file: <stdio.h> not found."))
            self.assertEqual(advice("src"), [])
            self.assertEqual(include_advice(root, [source], policy["omitted_system_headers"]), [])

            entry["arguments"] = ["cc", "-nostdinc", "-c", str(source)]
            self.assertEqual(advice(), [])
            self.assertEqual(advice(args=["-I" + str(installed)]), rules)

            # A project-owned replacement must not inherit an external exception.
            replacement = root / "include/netlink/netlink.h"
            replacement.parent.mkdir(parents=True)
            replacement.write_text(header.read_text())
            entry["arguments"] = ["cc", "-Iinclude", "-isystem", str(installed),
                                  "-c", str(source)]
            self.assertEqual(advice(), [])


if __name__ == "__main__":
    unittest.main()
