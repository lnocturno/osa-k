"""Run Linux Checkpatch on a repository, working tree diff, commits or explicit files."""

import hashlib
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from osa_k.reporting.result import AnalysisResult, Coverage

from . import modes
from .diagnostics import DIAGNOSTIC, capture
from .exceptions import TOTAL, apply_exceptions, declare_layouts, total_counts
from .policy import checkpatch_config
from .report import summary
from .sources import patch_sources, read_sources


COMPLETE = re.compile(r"^(.+) has (?:style problems, please review|"
                      r"no obvious style problems and is ready for submission)\.$", re.MULTILINE)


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
        self.requested = 0
        self.completed = 0
        self.ledger = ctx.findings
        declare_layouts(self.ledger, self.policy)

    def check(self, arguments, *, stdin=None, stdout, effective, sources=None, cwd=None,
              revision=None):
        if any(
            arg in {"--fix", "--fix-inplace"} or arg.startswith(("--fix=", "--fix-inplace="))
            for arg in arguments
        ):
            self.failures.append("Automatic fixes are disabled")
            print("checkpatch is read-only; automatic fixes are not supported", file=sys.stderr)
            return 2
        options = [arg for arg in arguments if arg.startswith("-")]
        paths = [arg for arg in arguments if not arg.startswith("-")]
        selected = [path for path in paths if self.scope.includes(Path(cwd or ".") / path)]
        if paths and self.inventory.basis == "unknown":
            self.inventory.select("requested", selected, candidates=paths)
        if paths and not selected:
            print("No input files in the selected source scope; nothing to check.", file=sys.stderr)
            return 0
        if selected and Path(cwd or ".").resolve() != self.root:
            selected = [str((Path(cwd or ".") / path).absolute()) for path in selected]
        color = "--color=never"
        file_mode = ["-f"] if selected and not {"-", "-f", "--file"}.intersection(options) else []
        command = [
            self.executable,
            color,
            *file_mode,
            *options,
            *selected,
            "--no-fix",
            "--no-fix-inplace",
        ]
        expected = len(selected) + options.count("-")
        if stdin is not None:
            stdin.seek(0)
            digest = hashlib.file_digest(stdin, "sha256").hexdigest()
            stdin.seek(0)
            self.inventory.patches.append({"revision": revision, "sha256": digest})
        self.requested += expected
        with self.measure("native"):
            status, diagnostics, failures = self._invoke(command, stdin, stdout)
        return self._evaluate(status, diagnostics, failures, effective, expected, sources,
                              selected, stdin, revision)

    def _invoke(self, command, stdin, stdout):
        start = stdout.tell()
        with (
            tempfile.TemporaryDirectory(prefix="kernel-checkpatch.") as directory,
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
            if (self.root / ".git").exists():
                env.update(GIT_DIR=str(self.root / ".git"), GIT_WORK_TREE=str(self.root))
            try:
                status = self.process.run(
                    command,
                    cwd=scratch,
                    stdin=stdin,
                    stdout=stdout,
                    stderr=errors,
                    env=env,
                    progress="Checkpatch",
                ).returncode
            finally:
                # Keep stdout visible during analysis and stderr even on interruption.
                stdout.seek(start)
                diagnostics = stdout.read()
                errors.seek(0)
                failures = errors.read()
                with self.reports.log_path("checkpatch.stderr.log", truncate=False).open(
                    "ab"
                ) as saved:
                    saved.write(failures)
                stdout.write(failures)
                stdout.flush()
        return status, diagnostics, failures

    def _evaluate(self, status, diagnostics, failures, effective, expected, sources, selected, stdin, revision):
        try:
            if sources is None:
                if stdin is None:
                    sources = read_sources(self.scope, selected)
                else:
                    stdin.seek(0)
                    sources = {
                        name: source
                        for name, source in patch_sources(stdin.read()).items()
                        if self.scope.includes(self.root / name)
                    }
            if stdin is None:
                for name, source in sources.items():
                    self.inventory.remember(f"source/{name}", source.encode(errors="surrogateescape"))
            filtered, exempt, accounted = apply_exceptions(
                diagnostics, self.root, sources, self.policy, self.ledger, revision
            )
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            # A broken exception must not discard the diagnostics already collected.
            capture(self.ledger, diagnostics.decode(errors="surrogateescape"),
                    self.root, {}, {}, revision)
            effective.write(diagnostics + failures)
            self.failures.append(str(error))
            print(f"Checkpatch exceptions: {error}", file=sys.stderr, flush=True)
            return 2
        effective.write(filtered + failures)
        for kind, count in sorted(exempt.items()):
            print(
                f"Checkpatch: {count} approved {kind} exceptions; "
                "original diagnostics retained in the full report.",
                file=sys.stderr,
                flush=True,
            )
        return self._account(status, diagnostics, failures, filtered, expected, accounted, effective, selected)

    def _account(self, status, diagnostics, failures, filtered, expected, accounted, effective, selected):
        if failures:
            # Native file mode can exit zero after diff fails to read an input.
            self.failures.append("Checkpatch emitted errors on stderr")
            return status or 2
        if status not in (0, 1):
            self.failures.append(f"Checkpatch failed with exit {status}")
            return status
        # A patch is a single native input even when it touches multiple files.
        text = diagnostics.decode(errors="replace")
        totals = TOTAL.findall(text)
        # Coverage belongs to the requested project names, including distinct aliases.
        requested = Counter(self.root / name for name in selected)
        finished = Counter(self.root / name for name in COMPLETE.findall(text))
        if len(totals) != expected:
            message = f"Incomplete Checkpatch output: expected {expected} totals, got {len(totals)}"
        elif Counter(DIAGNOSTIC.findall(text)) != total_counts(totals):
            message = "Incomplete Checkpatch output: diagnostics disagree with native totals"
        elif selected and finished != requested:
            message = (f"Incomplete Checkpatch output: missing completions {list((requested - finished).elements())}, "
                       f"unexpected completions {list((finished - requested).elements())}")
        elif not status and DIAGNOSTIC.search(text):
            message = "Checkpatch exited successfully with native findings"
        elif status and not accounted:
            if not DIAGNOSTIC.search(filtered.decode(errors="replace")):
                self.failures.append("Checkpatch failed without active diagnostics")
            else:
                self.completed += expected
            return status
        else:
            self.completed += expected
            return 0
        self.failures.append(message)
        print(message, file=sys.stderr, flush=True)
        effective.write((message + "\n").encode())
        return status or 2

    def analyze(self, selection):
        mode, base = selection.mode, selection.base
        arguments = ["-"] if mode == "stdin" else [str(self.root / path) for path in selection.files]
        self.reports.log_path("checkpatch.stderr.log")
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
        summary(self.policy, self.reports, effective, self.ledger.rows, result,
                mode, counts)
        self.reports.show_log(log, "Full report")
        self.reports.show_log(effective, "Policy report")
        return result
