"""Exercise coccicheck dispatch in an isolated checkout."""

from compression import zstd
import json
from pathlib import Path

from .fixture import COCCI, CoccicheckCase


class CoccicheckDispatchTest(CoccicheckCase):
    def test_free_slot_starts_another_rule_without_reordering_the_log(self):
        (self.rules / "a-first.cocci").write_text(self.rule.read_text())
        spatch = self.bin / "spatch"
        hook = 'if os.environ.get("FIXTURE_STATUS"):'
        spatch.write_text(spatch.read_text().replace(hook, """import time
marker = Path(os.environ["FIXTURE_MARKER"])
if "a-first.cocci" in Path(args[args.index("--cocci-file") + 1]).name:
    deadline = time.monotonic() + 5
    while not marker.exists():
        if time.monotonic() > deadline:
            sys.exit(9)
        time.sleep(0.01)
    print("first rule")
else:
    print("second rule")
    marker.touch()
""" + hook))
        env = dict(self.env, FIXTURE_EMPTY="1", FIXTURE_MARKER=str(self.root / "started"))
        result = self.run_driver(COCCI, str(self.source), env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.invocations()), 2)
        log = (self.root / ".osa-k/cocci_kernel.log").read_text()
        self.assertLess(log.index("first rule"), log.index("second rule"))

    def test_jobs_do_not_change_parser_inputs_or_order(self):
        for i in range(70):
            self.source.with_name(f"sample-{i}.c").touch()
        self.init_repository()
        snapshots = []
        for jobs in ("1", "2", "8"):
            result = self.run_driver(COCCI, env=dict(self.env, BUILD_JOBS=jobs, FIXTURE_EMPTY="1"))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            calls = self.invocations()
            groups = [Path(args[args.index("--file-groups") + 1]) for args in calls]
            self.assertGreater(len(groups), 1)
            snapshots.append([group.read_bytes() for group in sorted(groups)])
            self.calls.unlink()
        self.assertEqual(snapshots[0], snapshots[1])
        self.assertEqual(snapshots[1], snapshots[2])

    def test_worker_streams_cannot_interleave_partial_lines(self):
        other = self.source.with_name("other.c")
        other.write_text(self.source.read_text())
        self.init_repository()
        spatch = self.bin / "spatch"
        body = spatch.read_text().replace(
            'if os.environ.get("FIXTURE_STATUS"):',
            '''import time
source = next(name for name in files if name)
sys.stdout.write(source + ":1:")
sys.stdout.flush()
barrier = Path(os.environ["FIXTURE_BARRIER"])
(barrier / Path(source).name).touch()
deadline = time.monotonic() + 5
while len(list(barrier.iterdir())) != 2:
    if time.monotonic() > deadline:
        sys.exit(9)
    time.sleep(0.01)
print("1: split finding", flush=True)
print("OSA_K_COCCI_COMPLETE", flush=True)
sys.exit(0)
if os.environ.get("FIXTURE_STATUS"):''')
        spatch.write_text(body)
        barrier = self.root / "barrier"
        barrier.mkdir()
        result = self.run_driver(COCCI,
                                  env=dict(self.env, FIXTURE_BARRIER=str(barrier)))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for path in (self.source, other):
            self.assertIn(f"{path.relative_to(self.root)}:1:1: [test [a]] split finding", result.stdout)
        calls = self.invocations()
        self.assertEqual(len(calls), 2)
        directory = Path(calls[0][calls[0].index("--file-groups") + 1]).parent
        logs = sorted(directory.glob("*/worker-*.log"))
        self.assertEqual(len(logs), 2)
        for log in logs:
            self.assertEqual(log.read_text().count("split finding"), 1)
        receipts = json.loads(zstd.decompress((logs[0].parent / "groups.json.zst").read_bytes()))
        self.assertEqual(len(receipts), len(logs))
        self.assertTrue(all(row["complete"] for row in receipts))
        self.assertCountEqual(self.selected_files(),
                              ["src/core/other.c", "src/core/sample.c"])

    def test_native_worker_selection_cannot_override_driver_partitions(self):
        for option in ("--jobs 2", "--jobs=2", "--max 2", "--index 0", "--file-groups list"):
            for metadata in (False, True):
                with self.subTest(option=option, metadata=metadata):
                    self.rule.write_text((f"// Options: {option}\n" if metadata else "")
                                         + "virtual report\n@r@\n@@\nprobe(...);\n")
                    result = self.run_driver(
                        COCCI, self.source,
                        env=dict(self.env, SPflags="" if metadata else option))
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("worker selection", result.stderr)
                    self.assertFalse(self.calls.exists())

    def test_report_path_rule_progress_and_verbose_commands(self):
        for option in ((), ("--verbose",)):
            result = self.run_driver(COCCI, self.source, *option)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn(f"Full log: {self.root}/.osa-k/cocci_kernel.log",
                          result.stderr)
            self.assertIn(f"[1/1] {self.rule.name}", result.stderr)
            self.assertEqual("  $ " in result.stderr, bool(option))
            self.assertNotIn("  $ ", (self.root / ".osa-k/cocci_kernel.log").read_text())

    def test_full_scope_includes_userspace_and_explicit_new_files(self):
        self.init_repository()
        header = self.source.with_suffix(".h")
        header.write_text("/* Tracked header. */\n")
        self.git("add", str(header))
        for name in ("src/core/scratch.c", "userspace/reader/main.c", "userspace/writer/main.c",
                     "userspace/include/shared.h", "userspace/extra/helper.test.c", "scripts/fixture.c",
                     "test/fixture.c", "build/generated.c"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("/* Not a module input. */\n")
        self.git("add", "userspace", "build", "scripts", "test")
        result = self.run_driver(COCCI)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        files = self.selected_files()
        self.assertCountEqual([p for p in files if p],
                              ["src/core/sample.c", "src/core/sample.h",
                               "userspace/reader/main.c", "userspace/writer/main.c",
                               "userspace/include/shared.h"])
        result = self.run_driver(COCCI, "src/core/scratch.c")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        files = self.selected_files()
        self.assertEqual([p for p in files if p], ["src/core/scratch.c"])

    def test_full_scan_partitions_module_userspace_and_shared_headers_once_per_rule(self):
        self.init_repository()
        self.source.write_text(self.source.read_text() + "/* Changed. */\n")
        header = self.source.with_suffix(".h")
        header.write_text("/* New tracked header. */\n")
        user = self.root / "userspace/example.c"
        user.write_text("/* Userspace. */\n")
        userspace = ("userspace/reader/main.c", "userspace/writer/main.c",
                     "userspace/include/shared.h")
        for name in userspace:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("/* Selected userspace source. */\n")
        self.git("add", str(header), "userspace")
        result = self.run_driver(COCCI)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(len(self.invocations()), 2)
        files = self.selected_files()
        self.assertCountEqual([p for p in files if p],
                              ["src/core/sample.c", "src/core/sample.h", *userspace])

    def test_comma_separated_virtual_modes_support_report(self):
        self.rule.write_text("virtual patch, report, context\n@r@\n@@\nprobe(...);\n")
        result = self.run_driver(COCCI, str(self.source))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(len(self.invocations()), 1)

    def test_source_writing_flags_are_rejected_before_analysis(self):
        before = self.source.read_bytes()
        for flags in ("--in-place", "--out-place", "-o src/core/sample.c"):
            for metadata in (False, True):
                with self.subTest(flags=flags, metadata=metadata):
                    self.rule.write_text((f"// Options: {flags}\n" if metadata else "")
                                         + "virtual report\n@r@\n@@\nprobe(...);\n")
                    env = dict(self.env, SPflags="" if metadata else flags)
                    result = self.run_driver(COCCI, str(self.source), env=env)
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("read-only", result.stderr)
                    self.assertFalse(self.calls.exists())
                    self.assertEqual(self.source.read_bytes(), before)
