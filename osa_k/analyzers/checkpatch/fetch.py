"""Publish a self-contained Linux Checkpatch snapshot for a build job."""

import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from osa_k.runtime import process

REPOSITORY = "https://github.com/torvalds/linux.git"
MASTER = "refs/heads/master"
FETCH_SECONDS = 45
LOOKUP_SECONDS = 8
CURL = ("curl", "--disable", "--fail", "--location", "--silent", "--show-error",
        "--connect-timeout", "4")
FILES = (
    "scripts/checkpatch.pl",
    "scripts/spelling.txt",
    "scripts/const_structs.checkpatch",
    "Documentation/dev-tools/checkpatch.rst",
)


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("Checkpatch fetch deadline expired")
    return seconds


def resolve(revision, deadline):
    if re.fullmatch(r"[a-fA-F0-9]{40}", revision):
        return revision.lower()
    if revision != "master":
        raise ValueError("Checkpatch revision must be master or a full Linux commit SHA")
    # Ask for the object ID alone. Shared CI runners may exhaust the API quota.
    try:
        head = process.run(
            [*CURL, "--retry", "1", "--header", "Accept: application/vnd.github.sha",
             f"https://api.github.com/repos/torvalds/linux/commits/{MASTER}"],
            check=True, stdout=subprocess.PIPE, text=True,
            timeout=min(LOOKUP_SECONDS, remaining(deadline))).stdout
        match = re.fullmatch(r"([0-9a-f]{40})\n?", head)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(f"Linux master API lookup failed ({error}). Trying Git.", file=sys.stderr, flush=True)
        head = process.run(
            ["git", "ls-remote", "--exit-code", REPOSITORY, MASTER],
            env=dict(os.environ, GIT_TERMINAL_PROMPT="0"), check=True, stdout=subprocess.PIPE,
            text=True, timeout=min(LOOKUP_SECONDS, remaining(deadline))).stdout
        match = re.fullmatch(r"([0-9a-f]{40})\s+refs/heads/master\n?", head)
    if not match:
        raise ValueError("Ambiguous Linux master reference")
    return match[1]


def download(sha, staging, deadline):
    command = [*CURL, "--parallel", "--fail-early", "--retry", "3", "--retry-all-errors",
               "--max-time", "15"]
    for name in FILES:
        path = staging / name
        path.parent.mkdir(parents=True, exist_ok=True)
        command.extend(["--output", str(path), f"https://raw.githubusercontent.com/torvalds/linux/{sha}/{name}"])
    process.run(command, check=True, timeout=remaining(deadline))


def require_new(destination):
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"Checkpatch output already exists: {destination}")


def fetch(revision, destination):
    require_new(destination)
    started = time.monotonic()
    deadline = started + FETCH_SECONDS
    try:
        sha = resolve(revision, deadline)
        resolved = time.monotonic()
        publish(revision, sha, destination, deadline)
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        raise ValueError(f"Checkpatch fetch failed after {time.monotonic() - started:.2f}s: {error}") from error
    print(f"Checkpatch fetch: revision {resolved - started:.2f}s, snapshot {time.monotonic() - resolved:.2f}s",
          file=sys.stderr)
    return sha


def publish(revision, sha, destination, deadline):
    reference = MASTER if revision == "master" else sha
    lines = [f"Repository: {REPOSITORY}", f"Ref: {reference}", f"Commit: {sha}"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".checkpatch-") as temp:
        staging = Path(temp) / "snapshot"
        download(sha, staging, deadline)
        for name in FILES:
            path = staging / name
            if not path.is_file() or not path.stat().st_size:
                raise ValueError(f"Missing or empty Checkpatch asset: {name}")
            lines.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {name}")
        (staging / "scripts/checkpatch-source.txt").write_text("\n".join(lines) + "\n")
        # Image builders and the eventual job process may use different UIDs.
        for path in (staging, *staging.rglob("*")):
            path.chmod(0o755 if path.is_dir() or path.name == "checkpatch.pl" else 0o644)
        require_new(destination)
        staging.rename(destination)
