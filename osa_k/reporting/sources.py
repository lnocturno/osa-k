"""Record distinct project paths independently of native coverage units."""

from collections import Counter
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path

from osa_k import SCHEMA_VERSION
from osa_k.runtime.files import write_record
from .result import Coverage


@dataclass
class SourceInventory:
    root: Path
    basis: str = "unknown"
    selected: set[str] = field(default_factory=set)
    excluded: set[str] | None = None
    completed: set[str] | None = None
    patches: list[dict] = field(default_factory=list)
    input_sha256: dict[str, str] = field(default_factory=dict)
    kbuild: list[dict] = field(default_factory=list)
    inline_exceptions: list[dict] | None = None
    coccinelle: dict | None = None
    compilations: list[dict] = field(default_factory=list)
    required_sources: dict[str, list[str]] = field(default_factory=dict)
    configured: dict[str | None, set] = field(default_factory=dict)
    action_paths: dict[tuple, Path] = field(default_factory=dict)

    def compilation(self, commands, selected, excluded, *, profile=None, target, database, verified,
                    candidates):
        """Record original indices before adaptation, batching or execution."""
        for cmd in commands:
            self.configured.setdefault(cmd.target, set()).add(cmd.source)
        for cmd in selected:
            self.action_paths[profile, database, cmd.index] = cmd.source
        # A combined Clang scan has one action set per actual build target.
        targets = dict.fromkeys(cmd.target for cmd in commands) if target == "all" else [target]
        for label in targets:
            actions = [cmd for cmd in selected if cmd.target == label]
            skipped = [cmd for cmd in excluded if cmd.target == label]
            self.compilations.append(dict(
                profile=profile, target=label, database=database, total=len(commands), verified=verified,
                selected=[cmd.index for cmd in actions], completed=[], excluded=[cmd.index for cmd in skipped],
                sources=sorted(set(self.names(cmd.source for cmd in actions))),
                policy_excluded=sorted(set(self.names(cmd.source for cmd in skipped))),
                missing=sorted(self.names(set(candidates) - {cmd.source for cmd in actions})),
            ))

    def finish_commands(self, finished):
        """One completion per planned (profile, database, index), including repeated C paths."""
        pending = self.action_paths.keys()
        counts = Counter()
        for row in self.compilations:
            counts.update(selected=len(row["selected"]), excluded=len(row["excluded"]))
        completed = set()
        for action in finished:
            if action not in pending or action in completed:
                raise ValueError(f"Unknown or repeated compiler completion: {action}")
            completed.add(action)
        for row in self.compilations:
            row["completed"] = [i for i in row["selected"]
                                if (row["profile"], row["database"], i) in completed]
        omitted = (path for row in self.compilations for key in ("policy_excluded", "missing")
                   for path in row[key])
        self.actions(self.action_paths.values(), (self.action_paths[key] for key in completed), omitted)
        return Coverage("translation_unit", counts["selected"], len(completed), counts["excluded"])

    def compilation_details(self, targets):
        """Only complete target inventories can prove inactivity across the build."""
        omitted = self.excluded or set()
        policy = {p for item in self.compilations for p in item["policy_excluded"]}
        configured = {target: set(self.names(paths)) for target, paths in self.configured.items()}
        known = set().union(*configured.values())
        other = (omitted & known) - policy
        missing = sorted(omitted - policy - other)
        complete = set(targets) <= self.configured.keys() and all(item["verified"] for item in self.compilations)
        rows = []
        for item in self.compilations:
            paths = set(item["missing"])
            other_only = paths & (known - configured.get(item["target"], set()))
            rows.append(dict(item, missing=sorted(paths - other_only), other_targets=sorted(other_only)))
        return dict(inputs=rows, policy_excluded=sorted(policy),
                    other_targets=sorted(other), inactive=missing if complete else [],
                    unobserved=[] if complete else missing)

    def remember(self, name, data):
        if not isinstance(data, bytes):
            data = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(data).hexdigest()
        if self.input_sha256.setdefault(name, digest) != digest:
            raise ValueError(f"Analysis input changed during the run: {name}")

    def names(self, paths):
        for path in paths:
            try:
                name = (self.root / path).relative_to(self.root)
            except ValueError:
                continue
            if ".." not in name.parts:
                yield name.as_posix()

    def select(self, basis, paths, *, candidates=None):
        self.basis = basis
        self.selected.update(self.names(paths))
        if candidates is not None:
            self.excluded = set(self.names(candidates)) - self.selected

    def actions(self, expected, finished, omitted):
        """A path completes only when all its selected compiler actions finish."""
        counts = Counter(self.names(expected))
        self.select("build", counts)
        self.excluded = set(self.names(omitted)) - self.selected
        missing = counts - Counter(self.names(finished))
        self.completed = self.selected - missing.keys()

    def publish(self, directory, result, selection, *, targets=()):
        def paths(items):
            return sorted(items) if items is not None else None

        write_record(directory / "sources.json", {
            "schema_version": SCHEMA_VERSION, "analyzer": result.analyzer, "basis": self.basis,
            "selection": selection,
            "selected": paths(self.selected) if self.basis != "unknown" else None,
            "excluded": paths(self.excluded), "completed": paths(self.completed),
            "patches": self.patches, "input_sha256": self.input_sha256,
            **({"kbuild": self.kbuild} if self.kbuild else {}),
            **({"coccinelle": self.coccinelle} if self.coccinelle is not None else {}),
            **({"compilation": self.compilation_details(targets)} if self.compilations else {}),
            "coverage": result.coverage.record() if result.coverage else None,
        })
