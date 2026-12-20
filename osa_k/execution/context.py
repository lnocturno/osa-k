"""One resolved policy, source scope and runtime services for a driver."""

import json
import os
from dataclasses import dataclass, field
from functools import cached_property

from osa_k.compilation.request import Compilation
from osa_k.runtime import process as native
from osa_k.runtime.jobs import resolve_jobs
from osa_k.policy.resolution import ResolvedPolicy, resolve
from osa_k.project import Project
from osa_k.registry import ANALYZERS
from osa_k.reporting.reports import Reports
from osa_k.runtime.timing import measure
from osa_k.runtime.files import write_record


@dataclass(frozen=True)
class AnalysisContext:
    project: Project
    policy: ResolvedPolicy
    configuration_sha256: str
    binary: str | None = None
    jobs: int = 1
    compilation: Compilation = field(default_factory=lambda: Compilation({}))
    reports: Reports | None = None
    process: object = native
    timing: dict = field(default_factory=dict)

    def measure(self, name):
        return measure(self.timing, name)

    @classmethod
    def create(cls, project, name, *, expected=None, jobs=None, compilation=None, reports=None,
               target=None, binary=None):
        policy = resolve(name, project.paths.root, project, target=target)
        digest = policy.verify(expected)
        return cls(project, policy, configuration_sha256=digest, jobs=resolve_jobs(jobs),
                   compilation=compilation or Compilation({}), reports=reports, binary=binary)

    @property
    def executable(self):
        return self.binary or ANALYZERS[self.policy.name].executable(os.environ)

    @property
    def root(self):
        return self.policy.root

    @property
    def rules(self):
        return self.policy.rules

    @property
    def settings(self):
        return self.policy.settings

    @property
    def scope(self):
        return self.policy.scope

    @cached_property
    def header_search(self):
        from osa_k.compilation.headers import HeaderSearch

        return HeaderSearch()

    @cached_property
    def sources(self):
        from osa_k.reporting.sources import SourceInventory

        return SourceInventory(self.root)

    @cached_property
    def findings(self):
        from osa_k.reporting.findings import Findings

        return Findings(self.policy.name)

    @cached_property
    def modules(self):
        return tuple(self.root / module for module in self.project.spec.modules)


def execute_driver(project, name, selection, *, directory, **options):
    def run():
        from osa_k.reporting.policy import save_policy

        reports = Reports(directory / "artifacts", directory / "summary.log")
        ctx = AnalysisContext.create(project, name, reports=reports, target=selection.scope, **options)
        with ctx.measure("analysis"):
            result = ANALYZERS[name].execute(ctx, selection)
        with ctx.measure("publication"):
            entries = (ctx.findings.source_declarations() if ANALYZERS[name].family == "source"
                       else ctx.sources.inline_exceptions)
            if entries is not None:
                policy = json.loads((directory / "policy.json").read_bytes())
                save_policy(directory, dict(policy, inline_exceptions=entries))
            ctx.sources.publish(directory, result, selection.record(), targets=ctx.project.ops.targets)
            write_record(directory / "findings.json.zst", ctx.findings.record(result))
        result.timing.update(ctx.timing)
        write_record(directory / "driver.json", result.record())
        return result.status

    return native.entrypoint(run)
