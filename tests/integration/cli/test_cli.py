"""Exercise the CLI against project configuration in a separate Git checkout."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from osa_k.registry import ANALYZERS
from tests.fixtures.project import KIT, copy_config


class SourceCheckoutTest(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="kernel checks ")))
        self.root = directory / "other-project"
        self.root.mkdir()
        self.policy = copy_config(self.root) / "checkpatch/config.json"
        self.reports = directory / "patch reports"
        self.source = self.root / "src/example.c"
        self.source.write_text("int value;\n")
        (self.source.parent / "generated.mod.c").touch()
        (self.root / "outside.h").touch()
        self.env = dict(os.environ, CHECKPATCH_PATH=str(directory), PYTHONPATH=str(KIT))
        self.tool = directory / "checkpatch.pl"
        self.tool.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            "from pathlib import Path\n"
            "assert '--strict' in (Path(os.environ['CHECKPATCH_CONFIG_DIR']) / '.checkpatch.conf').read_text()\n"
            "print('total: 0 errors, 0 warnings, 0 checks, 1 lines checked')\n"
            "if '-' not in sys.argv: print('src/example.c has no obvious style problems and is ready for submission.')\n"
            "print(sys.stdin.read() if '-' in sys.argv else ' '.join(sys.argv[1:]))\n"
        )
        self.tool.chmod(0o755)
        self.git("init", "-q")
        self.git("add", ".")
        self.git(
            "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "base"
        )

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True)

    def invoke(self, *args):
        self.reports = self.root.parent / f"report {len(list(self.root.parent.iterdir()))}"
        return subprocess.run(
            [sys.executable, "-B", "-m", "osa_k", "run", "checkpatch",
             "--run-dir", self.reports, *args],
            cwd=self.root,
            env=self.env,
            text=True,
            capture_output=True,
        )

    def test_command_and_module_share_the_public_interface(self):
        for option in ("--help", "--version"):
            outputs = [subprocess.check_output([sys.executable, "-B", *entry, option],
                                              cwd=self.root, env=self.env, text=True)
                       for entry in ((KIT / "osa-k",), ("-m", "osa_k"))]
            self.assertEqual(*outputs)
            if option == "--help":
                for command in ("project", "run", "policy", "self-test", "setup", "install"):
                    self.assertIn(command, outputs[0])
                self.assertNotIn("_driver", outputs[0])
                self.assertNotIn("_check", outputs[0])

    def test_long_options_require_exact_spelling(self):
        cases = (
            ("--ver",), ("run", "all", "--verb"), ("project", "validate", "--check-o"),
            ("report", "verify", "--run", ".", "--require-fu"), ("policy", "show", "--for=json"),
            ("fetch", "checkpatch", "--output", ".", "--rev", "master"),
            ("self-test", "--hel"), ("status", "--det"),
        )
        for args in cases:
            with self.subTest(args=args):
                result = subprocess.run([KIT / "osa-k", *args], cwd=self.root.parent, env=self.env,
                                        text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("usage: osa-k", result.stderr)

    def test_unsupported_python_stops_before_loading_the_cli(self):
        code = ("import runpy, sys; sys.version_info = (3, 13); sys.modules['osa_k.cli'] = None; "
                "runpy.run_module('osa_k', run_name='__main__')")
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=self.root, env=self.env,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Python 3.14 or newer required", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_build_without_zstandard_reports_the_missing_module(self):
        code = ("import runpy, sys; sys.modules['compression.zstd'] = None; "
                "runpy.run_module('osa_k', run_name='__main__')")
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=self.root, env=self.env,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("compression.zstd", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_unknown_run_options_fail_before_project_discovery(self):
        cases = [(name,) for name in (*ANALYZERS, "all")]
        cases.extend([("checkpatch", "-"), ("checkpatch", "--commits", "HEAD"),
                      ("checkpatch", "--base", "HEAD"), ("cppcheck", "src/example.c"),
                      ("coccicheck", "outside.c")])
        for args in cases:
            with self.subTest(args=args):
                result = subprocess.run(
                    [KIT / "osa-k", "run", *args, "--run-dir", self.reports, "--unknown-option=value"],
                    cwd=self.root.parent, env=self.env, input="", text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("unrecognized arguments: --unknown-option=value", result.stderr)
                self.assertFalse(self.reports.exists())

    def test_setup_links_the_installed_command_to_the_checkout(self):
        home = self.root.parent
        env = dict(self.env, HOME=str(home), PYTHONPATH="")
        command = home / ".local/bin/osa-k"
        subprocess.run([KIT / "osa-k", "setup"], cwd=home, env=env, check=True)
        self.assertEqual(command.resolve(strict=True), KIT / "osa-k")
        result = subprocess.run([sys.executable, "-B", command, "locate", "checkpatch"],
                                cwd=home, env=env, text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.strip(), str(self.tool))

    def test_project_run_records_each_input_mode(self):
        self.source.write_text("int changed;\n")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                 "commit", "-qam", "update source")
        for args, mode in (([], "full"), (["src/example.c"], "files"),
                           (["--base", "HEAD~"], "diff"), (["--commits", "HEAD~"], "commits")):
            with self.subTest(mode=mode):
                output = self.root / ".osa-k/reports"
                before = set(output.glob("run-*/reports/*/run.json"))
                result = subprocess.run([KIT / "osa-k", "run", "checkpatch", *args],
                                        cwd=self.root, env=self.env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                path, = set(output.glob("run-*/reports/*/run.json")) - before
                record = json.loads(path.read_text())
                self.assertEqual(record["selection"]["mode"], mode)
                inventory = json.loads((path.parent / "sources.json").read_bytes())
                self.assertEqual(inventory["selected"], ["src/example.c"])
                self.assertEqual(inventory["coverage"], record["coverage"])
                if mode in {"diff", "commits"}:
                    self.assertIsNone(inventory["completed"])
                    self.assertRegex(record["selection"]["base"], "^[0-9a-f]{40}$")
                    patch, = inventory["patches"]
                    self.assertRegex(patch["sha256"], "^[0-9a-f]{64}$")
                    self.assertEqual(patch["revision"], record["commit"]["output"] if mode == "commits" else None)
                else:
                    self.assertEqual(inventory["completed"], ["src/example.c"])
                if mode == "full":
                    self.assertEqual(inventory["excluded"], ["src/generated.mod.c"])
                self.assertEqual(record["outcome"], "clean")

    def test_managed_report_rejects_an_ambiguous_revision(self):
        self.git("tag", "release")
        self.git("branch", "release")
        for option in ("--base", "--commits"):
            result = self.invoke(option, "release")
            self.assertEqual(result.returncode, 2)
            self.assertIn("Cannot resolve comparison base", result.stdout + result.stderr)
            self.assertEqual(self.invoke(option, "refs/heads/release").returncode, 0)

    def test_commit_policy_uses_the_analyzed_revision_even_with_local_edits(self):
        self.source.write_text("/* checkpatch-suppress SPACING ; Historical. */\nint  value;\n")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                 "commit", "-qam", "add marker")
        self.source.write_text("/* checkpatch-suppress SPACING ; Local. */\nint  value;\n")
        proc = self.invoke("--commits", "HEAD~")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        policy = self.reports / "reports/checkpatch/policy.json"
        entry, = json.loads(policy.read_bytes())["inline_exceptions"]
        self.assertEqual(entry["reason"], "Historical.")
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()
        self.assertEqual(entry["revision"], revision)

    def test_gitlink_patch_has_no_source_paths_in_diff_or_commits(self):
        self.env["INCLUDE_VENDOR"] = "1"
        (self.root / "src/vendor").mkdir()
        self.git("update-index", "--add", "--cacheinfo", "160000",
                 subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip(),
                 "src/vendor")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "add link")
        for option in ("--base", "--commits"):
            reports = self.root / ".osa-k/reports"
            before = set(reports.glob("run-*/reports/*/run.json"))
            proc = subprocess.run([KIT / "osa-k", "run", "checkpatch", option, "HEAD~"],
                                  cwd=self.root, env=self.env, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            path, = set(reports.glob("run-*/reports/*/run.json")) - before
            inventory = json.loads((path.parent / "sources.json").read_bytes())
            self.assertEqual(inventory["selected"], [])
            self.assertEqual(inventory["coverage"]["completed"], 1)

    def test_diff_counts_selected_paths_and_completes_one_patch(self):
        self.source.unlink()
        (self.source.parent / "new.h").touch()
        (self.source.parent / "generated.mod.c").write_text("int generated;")
        self.git("add", "src")
        result = self.invoke("--base", "HEAD")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for line in ("Mode: diff", "Changed source files: 3", "Selected source files: 2",
                     "Excluded source files: 1", "Completed patches: 1/1", "Disabled categories: 3"):
            self.assertIn(line, result.stdout)
        self.assertNotIn("file reports", result.stdout)

    def test_skipped_and_incomplete_checks_use_the_assessed_outcome(self):
        result = self.invoke("--base", "HEAD")
        self.assertIn("Checkpatch: SKIPPED", result.stdout)
        self.assertIn("Completed patches: 0/0", result.stdout)
        self.tool.write_text("#!/bin/sh\nexit 0\n")
        result = self.invoke()
        self.assertIn("Checkpatch: INCOMPLETE (exit 2)", result.stdout)
        self.assertIn("Completed files: 0/1", result.stdout)
        self.assertIn("Available source files: 2", result.stdout)
        self.assertIn("Excluded source files: 1", result.stdout)
        self.assertIn("stdin must be the only input", self.invoke("-", "src/example.c").stderr)

    def test_scope_and_diff_use_the_project(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log = self.reports / "reports/checkpatch/artifacts/checkpatch.out"
        self.assertIn("src/example.c", log.read_text())
        self.assertNotIn("outside.h", log.read_text())
        self.assertNotIn("generated.mod.c", log.read_text())
        self.source.write_text("int changed;\n")
        result = self.invoke("--base", "HEAD")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("+int changed;", (self.reports / "reports/checkpatch/artifacts/checkpatch.out").read_text())

    def test_explicit_root_selects_files_outside_caller_directory(self):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "osa_k", "run", "checkpatch", "--root", self.root,
             "--run-dir", self.reports, "src/example.c", "outside.h"],
            cwd=self.root.parent, env=self.env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log = (self.reports / "reports/checkpatch/artifacts/checkpatch.out").read_text()
        self.assertIn(str(self.source), log)
        self.assertNotIn("outside.h", log)

    def test_native_cache_is_private_but_source_and_git_context_are_visible(self):
        cache = self.root / ".checkpatch-camelcase.git.original"
        cache.write_text("unchanged")
        (self.root / ".mailmap").write_text("# test\n")
        self.tool.write_text(f"""#!{sys.executable}
import subprocess
from pathlib import Path
for old in Path.cwd().glob('.checkpatch-camelcase.*'):
    old.unlink()
Path('.checkpatch-camelcase.git.new').touch()
assert Path('src/example.c').is_file()
subprocess.run(['git', 'ls-files', '--error-unmatch', 'src/example.c'], check=True)
subprocess.run(['git', 'log', '-1', '--format=%h'], check=True)
print('src/example.c has no obvious style problems and is ready for submission.')
print('total: 0 errors, 0 warnings, 0 checks, 1 lines checked')
""")
        self.source.write_text("int someValue;\n")
        for args in ((), ("--base", "HEAD"), ("src/example.c",)):
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(cache.read_text(), "unchanged")
                self.assertFalse((self.root / ".checkpatch-camelcase.git.new").exists())

    def test_missing_native_totals_cannot_pass(self):
        self.tool.write_text("#!/bin/sh\nexit 0\n")
        self.assertEqual(self.invoke("--base", "HEAD").returncode, 0)
        self.source.write_text("int changed;\n")
        for args in ((), ("--base", "HEAD"), ("src/example.c",)):
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("expected 1 totals, got 0", result.stdout + result.stderr)
        (self.source.parent / "other.h").touch()
        self.git("add", "src")
        self.tool.write_text("#!/bin/sh\necho 'total: 0 errors, 0 warnings, 1 lines checked'\n")
        result = self.invoke()
        self.assertEqual(result.returncode, 2)
        self.assertIn("expected 2 totals, got 1", result.stdout + result.stderr)

    def test_locate_and_scan_use_the_same_explicit_kernel_tree(self):
        tree = self.root.parent / "kernel"
        scripts = tree / "scripts"
        scripts.mkdir(parents=True)
        self.tool.rename(scripts / "checkpatch.pl")
        self.env.pop("CHECKPATCH_PATH")
        self.env.update(TARGET_KERNEL_RELEASE="test-release", KERNEL_BUILD=str(tree))
        cmd = [KIT / "osa-k", "locate", "checkpatch"]
        result = subprocess.run(cmd, env=self.env, text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.strip(), str(scripts / "checkpatch.pl"))
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.env.update(CHECKPATCH_PATH=str(tree / "missing"))
        result = subprocess.run(cmd, env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 3)
        self.assertIn("CHECKPATCH_PATH", result.stdout + result.stderr)

    def test_tool_error_survives_the_cli(self):
        self.tool.write_text("#!/bin/sh\necho 'native error' >&2\nexit 7\n")
        result = self.invoke("src/example.c")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("native error", result.stdout)

    def test_invalid_policy_does_not_run_checker(self):
        self.policy.write_text('{"scope": "sources"}')
        result = self.invoke()
        self.assertEqual(result.returncode, 2)
        self.assertIn("missing fields", result.stdout + result.stderr)
        self.assertFalse((self.reports / "reports/checkpatch/artifacts/checkpatch.out").exists())


if __name__ == "__main__":
    unittest.main()
