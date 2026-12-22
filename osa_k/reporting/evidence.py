"""Keep one independent report directory and inventory per managed run."""

import json
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from osa_k import SCHEMA_VERSION
from osa_k.runtime.files import write_record
from .result import AnalysisResult, Outcome, failure
from .audit import audit_snapshot
from .snapshot import evidence_hashes, snapshot


@dataclass
class ReportSession:
    directory: Path
    summary: Path
    execution: Path
    verified: bool = False

    @classmethod
    def create(cls, destination):
        destination.mkdir()
        (destination / "artifacts").mkdir()
        session = cls(destination, destination / "summary.log", destination / "execution.log")
        session.execution.touch()
        return session

    def receive(self, tool, status):
        """Require both the structured result and its human-readable summary."""
        if status in {130, 143, -2, -15}:
            return AnalysisResult.interrupted(tool, status if status > 0 else 128 - status)
        response = self.directory / "driver.json"
        if not response.is_file() or not self.summary.is_file() or not self.summary.stat().st_size:
            reason = f"{tool} did not publish a complete result (worker exit {status})"
            if tail := failure_excerpt(self.execution):
                reason += "\n" + tail
            return AnalysisResult.incomplete(tool, reason, status)
        try:
            result = AnalysisResult.read_worker(response, tool, status)
        except (ValueError, OSError) as error:
            return AnalysisResult.incomplete(tool, str(error), status)
        response.unlink()
        self.verified = True
        return result

    def finish(self, data, result, *, require_coverage=False, audit=False, resolve_sources=None):
        data.update(schema_version=SCHEMA_VERSION, **result.record())
        if self.verified:
            try:
                data["evidence_sha256"] = evidence_hashes(self.directory)
                if not result.failures:
                    if resolve_sources is not None:
                        data["project_info"]["required_sources"] = resolve_sources()
                    saved = snapshot(self.directory, result.analyzer, run=data, require_coverage=require_coverage)
            except (OSError, ValueError) as error:
                self.verified = False
                result = replace(result, outcome=Outcome.INCOMPLETE, failures=(*result.failures, failure(str(error))))
                data.update(result.record())
            else:
                if audit and not result.failures:
                    self.save_audit(saved)
        # A partial or contradictory worker summary must never advertise a pass.
        if result.failures and self.summary.is_file() and not self.verified:
            self.summary.replace(self.directory / "artifacts/driver-summary.log")
        if not self.summary.is_file() or not self.summary.stat().st_size:
            self.summary.write_text(f"{result.outcome.upper()}: " + "\n".join(item["message"] for item in result.failures) + "\n")
        write_record(self.directory / "run.json", data)
        print(self.summary.read_text(errors="replace"), end="", flush=True)
        print(f"Outcome: {result.outcome} (exit {result.status})", flush=True)
        return result

    def save_audit(self, saved):
        try:
            write_record(self.directory / "audit.json", audit_snapshot(saved))
        except (OSError, ValueError, AttributeError, IndexError, KeyError, TypeError) as error:
            print(f"Audit unavailable for {self.directory}: {error}", file=sys.stderr)


def failure_excerpt(path, limit=24):
    """Show a bounded execution tail when no authoritative report was produced."""
    lines = path.read_text(errors="replace").splitlines()
    return "\n".join(lines[-limit:])


def report_inventory(destination):
    """List retained files and their uncompressed sizes without dropping raw evidence."""
    sizes = {str(path.relative_to(destination)): path.stat().st_size
             for path in sorted(destination.rglob("*")) if path.is_file() and not path.is_symlink()}
    index = destination / "files.json"
    rows = [{"path": name, "bytes": size} for name, size in sizes.items()]
    index.write_text(json.dumps(rows, indent=2) + "\n")
    size = sum(sizes.values()) + index.stat().st_size
    print(f"Reports: {destination} "
          f"({len(rows) + 1} files, {size} bytes before compression)", flush=True)
    if size >= 16 * 1024 * 1024:
        print("Largest reports before compression (complete inventory: files.json):")
        for name in sorted(sizes, key=sizes.__getitem__, reverse=True)[:3]:
            print(f"  {sizes[name] / 1024 / 1024:.1f} MiB  {name}")
    print("\nOpen reports:")
    names = ("summary.log", "csa.json", "clang-tidy.json", "checkers.log", "findings.json.zst", "sources.json",
             "cppcheck.json",
             "sparse.json", "smatch.json",
             "checkpatch.effective.out", "cppcheck.log", "sparse.selected.log",
             "smatch.selected.log", "checkpatch.out", "sparse.log", "smatch.log",
             "cppcheck_checkers.log", "cppcheck.inputs.log", "rules.json", "policy.log",
             "exceptions.log", "run.json", "audit.json", "execution.log", "files.json")
    visible = [name for name in (*sizes, index.name) if Path(name).name in names]
    for name in sorted(visible, key=lambda name: (names.index(Path(name).name), name)):
        print(f"  {destination / name}")
