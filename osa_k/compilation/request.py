"""Plan target bindings once and acquire each distinct database once per worker."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Compilation:
    targets: dict[str, str]
    database: str | None = None
    manifest: str | None = None
    origin: str | None = None

    @classmethod
    def select(cls, profiles, database=None, manifest=None):
        targets = {name: profile["target"] for name, profile in profiles.items()}
        if not targets or not database:
            return cls(targets)
        return cls(targets, str(database), str(manifest) if manifest else None, "supplied")

    @property
    def needs_export(self):
        return bool(self.targets) and not self.database

    def reuse(self, database, manifest):
        if not manifest:
            raise ValueError("Shared compilation database requires a manifest")
        return Compilation(self.targets, str(database), str(manifest), "shared")

    @classmethod
    def from_record(cls, data):
        if (not isinstance(data, dict) or set(data) != {"targets", "database", "manifest", "origin"}
                or not isinstance(data["targets"], dict)
                or any(not isinstance(x, str) or not x for kv in data["targets"].items() for x in kv)
                or any(p is not None and (not isinstance(p, str) or not Path(p).is_absolute())
                       for p in (data["database"], data["manifest"]))
                or data["origin"] not in (None, "supplied", "shared")
                or (data["origin"] is None) != (data["database"] is None)
                or bool(data["targets"]) != bool(data["database"])
                or data["manifest"] and not data["database"]
                or data["origin"] == "shared" and not data["manifest"]):
            raise ValueError("Invalid worker compilation inputs")
        return cls(**data)

    def verify(self, profiles):
        if self.targets != self.select(profiles).targets:
            raise ValueError("Compilation inputs changed after planning")
        return self


@dataclass(frozen=True)
class Database:
    path: Path
    scope: str
    commands: list
    verified: bool


def acquire(ctx, result):
    """The coordinator owns exports. Workers only bind the exact bytes they parse."""
    from .manifest import bind

    request = ctx.compilation
    if not request.database:
        raise ValueError("Missing planned compilation database")
    targets = set(request.targets.values())
    scope = next(iter(targets)) if len(targets) == 1 else "all"
    path = Path(request.database)
    try:
        commands, ctx.sources.required_sources = bind(
            ctx.project, path, manifest=request.manifest, scope=scope, evidence=ctx.sources.input_sha256)
    except (OSError, ValueError) as error:
        result["failures"].append(str(error))
        return {}
    key = "all" if "database/all" in ctx.sources.input_sha256 else scope
    database = Database(path, key, commands, bool(request.manifest))
    return dict.fromkeys(request.targets, database)
