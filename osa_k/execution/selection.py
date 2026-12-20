"""The requested scope, independent of how compiler commands are acquired."""

from dataclasses import dataclass, replace
import os
from pathlib import Path
import re


def inspection_selection(spec, args):
    rule = os.environ.get("cocci") if "rule" in spec.selectors else None
    return Selection("rule" if rule else "full", rule=rule or None,
                     scope=args.scope if "scope" in spec.selectors and args.scope != "all" else None,
                     profile=args.profile if "profile" in spec.selectors else None)


@dataclass(frozen=True)
class Selection:
    mode: str = "full"
    files: tuple[str, ...] = ()
    base: str | None = None
    profile: str | None = None
    scope: str | None = None
    rule: str | None = None
    resolved_files: tuple[str, ...] = ()

    def normalized(self, root):
        """Bind project paths to their destinations, independent of CLI spelling."""
        if not self.files:
            return self
        names, targets = [], []
        for value in self.files:
            requested = root / value
            target = requested.resolve()
            path = Path(os.path.abspath(requested))
            if not path.is_relative_to(root) or not target.is_relative_to(root):
                raise ValueError(f"Input outside the project: {value}")
            if path.resolve() != target:
                raise ValueError(f"Normalizing the path changes its destination: {value}")
            names.append(path.relative_to(root).as_posix())
            targets.append(target.relative_to(root).as_posix())
        return replace(self, files=tuple(names), resolved_files=tuple(targets))

    def record(self):
        data = {"mode": self.mode}
        if self.files:
            data.update(files=list(self.files), resolved_files=list(self.resolved_files))
        for key in ("base", "profile", "scope", "rule"):
            if (value := getattr(self, key)) is not None:
                data[key] = value
        return data

    def validate(self, spec, *, pinned=False):
        for key in ("profile", "scope", "rule"):
            value = getattr(self, key)
            if value is not None and (key not in spec.selectors or not isinstance(value, str) or not value):
                raise ValueError(f"Invalid {key} for {spec.name}")
        selector = {"files": "file", "diff": "base"}.get(self.mode, self.mode)
        if (selector not in spec.selectors or self.mode not in {"full", "files", "diff", "commits", "rule", "stdin"}
                or (self.mode == "rule") != bool(self.rule)
                or self.mode != "rule" and (self.mode == "files") != bool(self.files)
                or pinned and len(self.files) != len(self.resolved_files)
                or any(not isinstance(p, str) or not p or p == "-" or pinned and
                       (Path(p).is_absolute() or ".." in Path(p).parts or str(Path(p)) != p)
                       for p in self.files + self.resolved_files)):
            raise ValueError(f"Input selectors and analysis mode disagree for {spec.name}")
        if self.mode in {"diff", "commits"}:
            if (not isinstance(self.base, str) or not self.base
                    or pinned and not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", self.base)):
                raise ValueError("Expected a resolved Git commit for comparison")
        elif self.base is not None:
            raise ValueError("Unexpected comparison revision")
        return self

    @classmethod
    def read(cls, data, spec):
        fields = ("files", "resolved_files")
        if not isinstance(data, dict) or any(not isinstance(data.get(key, []), list) for key in fields):
            raise ValueError("Invalid selection")
        values = data.copy()
        for key in fields:
            values[key] = tuple(data.get(key, ()))
        try:
            selection = cls(**values)
            if selection.record() == data:
                return selection.validate(spec, pinned=True)
        except TypeError as error:
            raise ValueError("Invalid selection") from error
        raise ValueError("Invalid selection fields")
