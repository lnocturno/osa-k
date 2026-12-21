"""Lossless invocation archives. Only public evidence is staged for offline readers."""

from compression import zstd
from contextlib import contextmanager, nullcontext
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import tarfile
import tempfile

from osa_k import SCHEMA_VERSION

CATALOG = ".osa-k-pack.json"


def public(name):
    parts = PurePosixPath(name).parts
    if parts[:3] == ("reports", "cppcheck", "artifacts"):
        return (parts[3:] == ("context-database.json",) or len(parts) == 5
                and parts[3].startswith("cppcheck-") and (parts[4] == "analysis.xml"
                or parts[4].startswith("context-") and parts[4].endswith(".ci")))
    return (name in {"result.json", "compilation/export.json", "compilation/compile_commands.json"}
            or len(parts) == 3 and parts[0] == "reports"
            and parts[2] in {"run.json", "policy.json", "sources.json", "findings.json.zst"})


def inventory(root):
    def fail(error):
        raise error

    for directory, folders, files in root.walk(on_error=fail):
        folders.sort()
        for path in [directory / name for name in sorted(folders + files)]:
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise ValueError(f"Expected regular report entries: {path}")
            if path == root / CATALOG:
                raise ValueError(f"Reserved archive path: {path}")
            yield path


def pack(root, output):
    if (not root.is_dir(follow_symlinks=False) or not (root / "result.json").is_file(follow_symlinks=False)
            or not (root / "reports").is_dir(follow_symlinks=False)):
        raise ValueError("Expected an invocation directory with a terminal result")
    if not output.name.endswith(".tar.zst") or output.resolve().is_relative_to(root.resolve()):
        raise ValueError("Choose a .tar.zst destination outside the invocation")
    if os.path.lexists(output):
        raise ValueError(f"Output already exists: {output}")
    entries = {}
    total = 0
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        staged = Path(temp) / "archive"
        options: dict[int, int] = {zstd.CompressionParameter.checksum_flag: 1}
        with zstd.open(staged, "wb", options=options) as stream, tarfile.open(
                fileobj=stream, mode="w|", dereference=True) as archive:
            for path in inventory(root):
                name = path.relative_to(root).as_posix()
                info = archive.gettarinfo(str(path), arcname=name)
                if info.isdir():
                    archive.addfile(info)
                    entries[name] = None
                    continue
                with path.open("rb") as file:
                    entries[name] = hashlib.file_digest(file, "sha256").hexdigest()
                    file.seek(0)
                    archive.addfile(info, file)
                total += info.size
            data = json.dumps(dict(version=1, entries=entries), sort_keys=True).encode()
            info = tarfile.TarInfo(CATALOG)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        # Never publish an inconsistent archive if a log changed while being packed.
        read_archive(staged)
        os.link(staged, output)
    with output.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    return dict(schema_version=SCHEMA_VERSION, archive=str(output), sha256=digest, bytes=output.stat().st_size,
                original_bytes=total, files=sum(value is not None for value in entries.values()))


def check_member(item, seen, directory, complete):
    name = item.name
    relative = PurePosixPath(name)
    if (complete or not relative.parts or relative.is_absolute() or ".." in relative.parts
            or name != str(relative) or name in seen or not (item.isdir() or item.isreg())
            or item.size < 0 or item.issparse()
            or any(seen.get(str(p), False) is not None for p in relative.parents if p.parts)):
        raise ValueError(f"Invalid report archive member: {name}")
    report_entry = len(relative.parts) == 2 and relative.parts[0] == "reports"
    if directory and report_entry and not item.isdir():
        raise ValueError(f"Expected an analyzer directory: {name}")
    if item.isdir():
        if item.size:
            raise ValueError(f"Unexpected directory payload: {name}")
        seen[name] = None
        if directory and (name in {"reports", "compilation"} or report_entry):
            (directory / name).mkdir()
        return True
    return False


def read_payload(source, name, directory):
    save = directory and public(name)
    if save:
        (directory / name).parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with (directory / name).open("xb") if save else nullcontext() as target:
        while block := source.read(1024 * 1024):
            digest.update(block)
            if target:
                target.write(block)
    return digest.hexdigest()


def check_trailer(stream, archive):
    # Consume the full frame, including its checksum and the tar end marker.
    remaining = stream.tell() - archive.offset
    while block := stream.read(1024 * 1024):
        if block.strip(b"\0"):
            raise ValueError("Unexpected trailing archive data")
        remaining += len(block)
    if remaining < 1024:
        raise ValueError("Truncated tar stream")


def read_archive(path, directory=None):
    seen = {}
    complete = False
    try:
        with zstd.open(path, "rb") as stream, tarfile.TarFile(fileobj=stream, mode="r", stream=True) as archive:
            for item in archive:
                name = item.name
                if check_member(item, seen, directory, complete):
                    continue
                source = archive.extractfile(item)
                if source is None:
                    raise ValueError(f"Missing report archive payload: {name}")
                if name == CATALOG:
                    expected = json.dumps(dict(version=1, entries=seen), sort_keys=True).encode()
                    if item.size != len(expected) or source.read() != expected:
                        raise ValueError("Report archive inventory or checksum mismatch")
                    complete = True
                    continue
                seen[name] = read_payload(source, name, directory)
            if not complete or "result.json" not in seen:
                raise ValueError("Missing report archive inventory")
            check_trailer(stream, archive)
    except (tarfile.TarError, zstd.ZstdError, EOFError) as error:
        raise ValueError(f"Invalid report archive: {error}") from error


@contextmanager
def report_directory(path):
    if path.is_file(follow_symlinks=False):
        with tempfile.TemporaryDirectory(prefix="osa-k-read-") as temp:
            directory = Path(temp)
            read_archive(path, directory)
            yield directory
    else:
        yield path
