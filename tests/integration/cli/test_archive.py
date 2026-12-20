"""Lossless transport with offline verdicts and native log checksums."""

from compression import zstd
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile

from osa_k.reporting.archive import pack, read_archive, report_directory
from tests.fixtures.managed import ManagedProject, validate_verification
from tests.fixtures.project import KIT


class ArchiveTest(ManagedProject):
    def setUp(self):
        super().setUp()
        self.run_dir = self.root / "invocation"
        self.archive = self.root / "report.tar.zst"
        self.env["CHECKPATCH_PATH"] = str(self.root)
        self.executable("checkpatch.pl", """\
            import sys
            print("WARNING:SPACING: fixture\\n#1: FILE: src/unit.c:1:\\n+int  x;\\n")
            print("src/unit.c has no obvious style problems and is ready for submission.")
            print("total: 0 errors, 1 warnings, 0 checks, 1 lines checked")
            sys.exit(1)
        """)
        self.invoke("checkpatch", "--run-dir", self.run_dir, status=1)

    def cli(self, *args, status=0):
        proc = subprocess.run([sys.executable, "-B", KIT / "osa-k", *args, "--format", "json"],
                              cwd=self.root, env=self.env, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, status, proc.stdout + proc.stderr)
        if status == 2:
            if args[:2] == ("report", "verify"):
                self.assertEqual(json.loads(proc.stdout)["state"], "invalid")
            else:
                self.assertFalse(proc.stdout)
            self.assertNotIn(b"Traceback", proc.stderr)
            return proc.stderr
        return json.loads(proc.stdout)

    def test_unexpected_report_file_is_rejected_before_and_after_packing(self):
        (self.run_dir / "reports/run.json").write_text("{}")
        pack(self.run_dir, self.archive)
        for path in (self.run_dir, self.archive):
            with self.subTest(path=path):
                self.cli("report", "verify", "--run", path, status=2)

    def test_round_trip_after_deleting_original(self):
        result = self.cli("report", "pack", "--run", self.run_dir, "--output", self.archive)
        self.assertEqual(result["sha256"], hashlib.sha256(self.archive.read_bytes()).hexdigest())
        with tarfile.open(self.archive) as tar:
            for path in self.run_dir.rglob("*"):
                if path.is_file():
                    name = path.relative_to(self.run_dir).as_posix()
                    self.assertEqual(tar.extractfile(name).read(), path.read_bytes())
        shutil.rmtree(self.run_dir)
        with report_directory(self.archive) as directory:
            self.assertFalse((directory / "reports/checkpatch/artifacts").exists())
        verified = self.cli("report", "verify", "--run", self.archive, "--require-full",
                            "--require-coverage", "--examples", "3", status=1)
        validate_verification(verified)
        row, = verified["runs"]["checkpatch"]["diagnostics"]["examples"]
        self.assertEqual((row["rule"], row["active_occurrences"]), ("SPACING", 1))
        self.assertEqual(self.cli("report", "findings", "--run", self.archive)["counts"]["active"], 1)
        audit = self.cli("policy", "audit", "checkpatch", "--run", self.archive, "--baseline", self.archive)
        self.assertEqual(audit["comparison"]["changes"], [])

    def test_reject_links_overwrite_and_damaged_native_records(self):
        link = self.run_dir / "alias"
        link.symlink_to("result.json")
        with self.assertRaises(ValueError):
            pack(self.run_dir, self.archive)
        self.assertFalse(self.archive.exists())
        link.unlink()
        pack(self.run_dir, self.archive)
        with self.assertRaises(ValueError):
            pack(self.run_dir, self.archive)
        data = self.archive.read_bytes()
        content = zstd.decompress(data)
        self.assertIn(b"+int  x;", content)
        for broken in (data[:-1], zstd.compress(content.replace(b"+int  x;", b"+int  z;"))):
            self.archive.write_bytes(broken)
            with self.assertRaises(ValueError):
                read_archive(self.archive)

    def test_reject_noncanonical_paths_and_duplicate_records(self):
        for names in (("../outside",), ("/absolute",), ("result.json", "result.json")):
            with tarfile.open(self.archive, "w:zst") as tar:
                for name in names:
                    tar.addfile(tarfile.TarInfo(name), io.BytesIO())
            with self.assertRaisesRegex(ValueError, "Invalid report archive member"):
                read_archive(self.archive)
