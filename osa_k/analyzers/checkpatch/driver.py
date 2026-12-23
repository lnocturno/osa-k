"""Run Linux Checkpatch on a repository, working tree diff, commits or explicit files."""

import hashlib
import os
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from osa_k.reporting.result import AnalysisResult, Coverage
from osa_k.runtime.process import anchor_tool_paths

from . import modes, native
from .exceptions import declare_layouts, index_exceptions, record
from .policy import checkpatch_config
from .report import render, summary
from .sources import patch_sources, read_sources


class Checkpatch:
    def __init__(self, ctx):
        self.root = ctx.root
        self.executable = ctx.executable
        self.policy = ctx.rules
        self.scope = ctx.scope
        self.reports = ctx.reports
        self.process = ctx.process
        self.measure = ctx.measure
        self.failures = []
        self.inventory = ctx.sources
        self.active = []
        self.requested = 0
        self.completed = 0
        self.ledger = ctx.findings
        declare_layouts(self.ledger, self.policy)

    def check(self, arguments, *, stdin=None, stdout, effective, sources=None, cwd=None,
              revision=None):
        command = [self.executable, "--color=never", "--no-fix", "--no-fix-inplace"]
        if stdin is None:
            expected = [str(path) for path in arguments if self.scope.includes(Path(cwd or ".") / path)]
            if self.inventory.basis == "unknown":
                self.inventory.select("requested", expected, candidates=arguments)
            if not expected:
                print("No input files in the selected source scope; nothing to check.", file=sys.stderr)
                return 0
            command.append("-f")
        else:
            expected = ["-"]
            stdin.seek(0)
            digest = hashlib.file_digest(stdin, "sha256").hexdigest()
            stdin.seek(0)
            self.inventory.patches.append({"revision": revision, "sha256": digest})
        self.requested += len(expected)
        with self.measure("native"):
            status, events, errors = self._invoke(command, expected, stdin, stdout)
        return self._evaluate(status, events, errors, effective, expected, sources, stdin, revision)

    def _invoke(self, command, expected, stdin, stdout):
        with (
            tempfile.TemporaryDirectory(prefix="kernel-checkpatch.") as directory,
            tempfile.NamedTemporaryFile() as events,
            tempfile.TemporaryFile() as errors,
        ):
            # Checkpatch replaces .checkpatch-camelcase.* in its working directory.
            # Keep relative source paths and Git context visible without sharing the cache.
            scratch = Path(directory)
            # Git refuses symlinked metadata such as .mailmap. Expose only source
            # trees here and let Git read its own files in the original worktree.
            roots = {name.split("/")[0] for name in self.policy["source_roots"]}
            for entry in self.root.iterdir():
                if entry.name in roots or ("." in roots and
                                           (entry.is_dir() or entry.suffix in self.policy["source_suffixes"])):
                    (scratch / entry.name).symlink_to(entry)
            (scratch / ".checkpatch.conf").write_text(checkpatch_config(self.policy))
            env = dict(os.environ, CHECKPATCH_CONFIG_DIR=directory)
            anchor_tool_paths(env)
            if (self.root / ".git").exists():
                env.update(GIT_DIR=str(self.root / ".git"), GIT_WORK_TREE=str(self.root))
            try:
                status = self.process.run(
                    [*command, f"--jsonl={events.name}", *expected],
                    cwd=scratch,
                    stdin=stdin,
                    stdout=stdout,
                    stderr=errors,
                    env=env,
                    progress="Checkpatch",
                ).returncode
            finally:
                # Keep stdout visible during analysis and stderr even on interruption.
                data = events.read()
                with self.reports.log_path("checkpatch.jsonl", truncate=False).open("ab") as saved:
                    saved.write(data)
                errors.seek(0)
                failures = errors.read()
                with self.reports.log_path("checkpatch.stderr.log", truncate=False).open(
                    "ab"
                ) as saved:
                    saved.write(failures)
                stdout.write(failures)
                stdout.flush()
        return status, data, failures

    def _sources(self, expected, stdin):
        if stdin is not None:
            stdin.seek(0)
            return {name: source for name, source in patch_sources(stdin.read()).items()
                    if self.scope.includes(self.root / name)}
        sources = read_sources(self.scope, expected)
        for name, source in sources.items():
            self.inventory.remember(f"source/{name}", source.encode(errors="surrogateescape"))
        return sources

    def _evaluate(self, status, events, errors, effective, expected, sources, stdin, revision):
        failures = []
        inputs = native.read(events, expected, failures)
        if errors:
            failures.append("Checkpatch emitted errors on stderr")
        if status not in (0, 1):
            failures.append(f"Checkpatch failed with exit {status}")
        elif status != int(any(entry.diagnostics for entry in inputs)):
            failures.append("Checkpatch exit status and diagnostics disagree")
        index = None
        try:
            if sources is None:
                sources = self._sources(expected, stdin)
            index = index_exceptions(sources, self.policy, self.ledger, revision)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            failures.append(f"Checkpatch exceptions: {error}")
        groups = record(inputs, self.root, sources or {}, self.policy, self.ledger, revision, index)
        render(inputs, groups, self.ledger, effective, self.active)
        effective.write(errors)
        exempt = Counter(row["rule"] for group in groups for row in group if row["suppressed"])
        for kind, count in sorted(exempt.items()):
            print(f"Checkpatch: {count} approved {kind} exceptions; "
                  "original diagnostics retained in the full report.", file=sys.stderr)
        if failures:
            self.failures.extend(failures)
            print(*failures, sep="\n", file=sys.stderr)
            return status or 2
        self.completed += len(expected)
        return int(any(not row["suppressed"] for group in groups for row in group))

    def analyze(self, selection):
        mode, base = selection.mode, selection.base
        arguments = ["-"] if mode == "stdin" else [str(self.root / path) for path in selection.files]
        self.reports.log_path("checkpatch.stderr.log")
        self.reports.log_path("checkpatch.jsonl")
        log = self.reports.log_path("checkpatch.out")
        effective = self.reports.log_path("checkpatch.effective.out")
        if mode != "full":
            print(f"Checkpatch: {mode} analysis", file=sys.stderr, flush=True)
            self.reports.show_log(log, "Full report")
        with log.open("w+b") as output, effective.open("wb") as selected:
            if mode == "full":
                status = modes.scan(self, output, selected)
            elif mode in {"files", "stdin"}:
                status = modes.files(self, arguments, output, selected)
            elif mode == "diff":
                status = modes.diff(self, base, output, selected)
            else:
                status = modes.commits(self, base, output, selected)
        unit = "patch" if mode in {"diff", "commits"} or "-" in arguments else "file"
        result = AnalysisResult.assessed(
            "checkpatch", status, findings=sum(not row["suppressed"] for row in self.ledger.rows),
            failures=self.failures,
            skipped=not self.requested and not status,
            coverage=Coverage(unit, self.requested, self.completed),
        )
        inventory = self.inventory
        if unit == "file" and self.requested == self.completed:
            inventory.completed = inventory.selected.copy()
        counts = None
        if inventory.excluded is not None:
            label = {"tracked": "Available", "changed": "Changed", "requested": "Requested"}[inventory.basis]
            counts = label, len(inventory.selected) + len(inventory.excluded), len(inventory.selected)
        summary(self.policy, self.reports, self.active, self.ledger.rows, result,
                mode, counts)
        self.reports.show_log(log, "Full report")
        self.reports.show_log(effective, "Policy report")
        return result
