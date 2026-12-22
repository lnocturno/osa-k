"""ProjectOps. A project declares commands, never in-process callbacks."""

from dataclasses import dataclass, field
import hashlib
import subprocess
from pathlib import Path

from osa_k.policy.schema import validate
from osa_k.runtime import process
from osa_k.runtime.process import required_tool, ToolError
from . import commands
from .coverage import source_targets, validate_sources


def string_map(value):
    return isinstance(value, dict) and all(
        isinstance(key, str) and key and isinstance(item, str) for key, item in value.items()
    )


@dataclass(frozen=True)
class ProjectOps:
    root: Path
    digest: str | None = None
    targets: dict[str, str] = field(default_factory=dict)
    environment: dict[str, str] | None = field(default=None, repr=False, compare=False)
    redirect_stdout: bool = field(default=False, repr=False, compare=False)
    commands: dict = field(default_factory=dict)
    manifest: Path | None = None
    metadata: dict = field(default_factory=dict)
    required_sources: dict = field(default_factory=dict)

    @classmethod
    def from_config(cls, root, directory, entry):
        validate(entry, {"commands": dict}, "ops")
        commands.validate_commands(entry["commands"])
        path = directory / "project.json"
        return cls(root, digest=hashlib.sha256(path.read_bytes()).hexdigest(),
                   commands=entry["commands"], manifest=path)

    def require(self, name, *, hint=""):
        if self.manifest is None or name not in self.commands:
            raise ValueError(f"Project does not implement ProjectOps.{name}{hint}")
        if hashlib.sha256(self.manifest.read_bytes()).hexdigest() != self.digest:
            raise ValueError(f"ProjectOps file changed after planning: {self.manifest}")

    def check_commands(self, operations=None):
        names = self.commands if operations is None else operations
        deferred = []
        for name in names:
            self.require(name)
            executable = self.commands[name]["command"][0]
            if name != "build_context" and "build_context" in names and "/" not in executable:
                deferred.append(name)
                continue
            try:
                required_tool(executable, directory=self.root)
            except ToolError as error:
                raise ToolError(f"ProjectOps.{name}", error, missing=error.state == "missing",
                                kind="project_dependency") from error
        return deferred

    def build_context(self):
        self.require("build_context")
        result = commands.call(self, "build_context", {})
        targets = source_targets(self.commands)
        fields = {"environment", "metadata"}
        if targets:
            fields.add("required_sources")
        if not isinstance(result, dict) or set(result) != fields:
            raise ValueError(f"ProjectOps.build_context requires {sorted(fields)}")
        if targets:
            validate_sources(result["required_sources"], targets)
        env = result.get("environment")
        if (not string_map(env) or not string_map(result.get("metadata"))
                or any(not k.isidentifier() or k.startswith("OSA_K_") or "\0" in v
                       for k, v in env.items())):
            raise ValueError("ProjectOps.build_context: invalid environment or metadata")
        return result

    def resolved_sources(self):
        """Resolve the requested names after the build has created its inputs."""
        return validate_sources(self.required_sources, source_targets(self.commands), root=self.root)

    def require_export(self, scope, *, hint=""):
        self.require("compile_commands", hint=hint)
        if scope != "all" and scope not in self.targets:
            raise ValueError(f"Invalid compilation scope: {scope}")

    def compile_commands(self, *, scope, output, log):
        self.require_export(scope, hint=" (provide --compile-commands FILE)")
        commands.call(self, "compile_commands", dict(scope=scope, output=str(output), log=str(log)))

    def kbuild_check(self, steps):
        """Hold the project lock across dependent module builds."""
        self.require("kbuild_check")
        spec = self.commands["kbuild_check"]
        statuses = []
        with commands.build_lock(self.root, spec.get("lock")) as descriptors:
            for module, checker, log in steps:
                if not checker or not all(isinstance(arg, str) and arg for arg in checker):
                    raise ValueError("Expected a nonempty checker argument vector")
                args = dict(module=str(module), checker=list(checker), log=str(log.absolute()))
                command = commands.expand(spec["command"], args)
                log.parent.mkdir(parents=True, exist_ok=True)
                with log.open("ab") as stream:
                    result = process.run(command, cwd=self.root, env=self.environment, pass_fds=descriptors,
                                         stdout=stream, stderr=subprocess.STDOUT, cancel_timeout=5)
                statuses.append(result.returncode)
        return statuses
