"""Extend installed Smatch data without changing it or dropping other models."""

import os
from pathlib import Path

MODEL = "kernel.unreachable.turn_off"


def installed_data(root, binary):
    explicit = os.environ.get("SMATCH_DATA_DIR")
    if explicit:
        candidates = [root / explicit]
    else:
        candidates = [root / "smatch_data"]
        if binary:
            directory = Path(binary).resolve().parent
            candidates.extend((directory / "smatch_data", directory.parent / "share/smatch/smatch_data"))
        candidates.append(Path.home() / "share/smatch/smatch_data")
    for directory in candidates:
        if (directory / MODEL).is_file():
            return directory.resolve()
    raise RuntimeError("Smatch data not found; set SMATCH_DATA_DIR to its smatch_data directory")


def prepare(ctx, destination):
    source = installed_data(ctx.root, ctx.binary)
    additions = {Path(path).name: (ctx.root / path).read_text()
                 for path in ctx.policy.models}
    for path in source.iterdir():
        if path.name not in additions:
            (destination / path.name).symlink_to(path)
    # Preserve upstream BUG/panic exceptions and all other installed models.
    for name, text in additions.items():
        upstream = source / name
        (destination / name).write_text(
            (upstream.read_text() if upstream.is_file() else "") + "\n" + text)
