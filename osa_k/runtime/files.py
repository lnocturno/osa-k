"""Publish complete evidence with an atomic rename."""

from compression import zstd
import json
from pathlib import Path
import shutil
import tempfile


def output_parent(root, category):
    return root / ".osa-k" / category


def output_directory(root, category):
    """Allocate a private directory for one operation in the project checkout."""
    parent = output_parent(root, category)
    if parent.resolve() != parent:
        raise ValueError(f"Output directory must not follow symlinks: {parent}")
    parent.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="run-", dir=parent))
    (directory / ".gitignore").write_text("*\n")
    return directory


def write_record(path, record):
    temporary = path.with_suffix(".tmp")
    if path.suffix == ".zst":
        temporary.write_bytes(zstd.compress(json.dumps(record, separators=(",", ":")).encode()))
    else:
        temporary.write_text(json.dumps(record, indent=2) + "\n")
    temporary.replace(path)


def compress(path):
    """Retain the original bytes until the complete compressed stream is closed."""
    target = path.with_suffix(path.suffix + ".zst")
    with path.open("rb") as source, zstd.open(target, "xb") as output:
        shutil.copyfileobj(source, output)
    path.unlink()
