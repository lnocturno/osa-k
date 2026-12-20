"""Publish a self-contained Linux Checkpatch snapshot for a build job."""

import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

REPOSITORY = "https://github.com/torvalds/linux.git"
MASTER = "refs/heads/master"
FILES = (
    "scripts/checkpatch.pl",
    "scripts/spelling.txt",
    "scripts/const_structs.checkpatch",
    "Documentation/dev-tools/checkpatch.rst",
)


def resolve(revision):
    if re.fullmatch(r"[a-fA-F0-9]{40}", revision):
        return revision.lower()
    if revision != "master":
        raise ValueError("Checkpatch revision must be master or a full Linux commit SHA")
    for attempt in range(3):
        try:
            head = subprocess.check_output(
                ["git", "ls-remote", "--exit-code", REPOSITORY, MASTER], timeout=60, text=True)
            break
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            if attempt == 2:
                raise
            print(f"Retrying Linux master resolution after {error}", file=sys.stderr)
            time.sleep(10 * (attempt + 1))
    match = re.fullmatch(r"([0-9a-f]{40})\s+refs/heads/master\n?", head)
    if not match:
        raise ValueError("Ambiguous Linux master reference")
    return match[1]


def download(sha, name, path):
    url = f"https://raw.githubusercontent.com/torvalds/linux/{sha}/{name}"
    subprocess.run(["curl", "--disable", "--fail", "--location", "--retry", "3",
                    "--retry-all-errors", "--connect-timeout", "15", "--max-time", "120",
                    "--silent", "--show-error", "--output", str(path), url], check=True)
    if not path.is_file() or not path.stat().st_size:
        raise ValueError(f"Missing or empty Checkpatch asset: {name}")


def require_new(destination):
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"Checkpatch output already exists: {destination}")


def fetch(revision, destination):
    require_new(destination)
    sha = resolve(revision)
    reference = MASTER if revision == "master" else sha
    lines = [f"Repository: {REPOSITORY}", f"Ref: {reference}", f"Commit: {sha}"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".checkpatch-") as temp:
        staging = Path(temp) / "snapshot"
        for name in FILES:
            path = staging / name
            path.parent.mkdir(parents=True, exist_ok=True)
            download(sha, name, path)
            lines.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {name}")
        (staging / "scripts/checkpatch-source.txt").write_text("\n".join(lines) + "\n")
        # Image builders and the eventual job process may use different UIDs.
        for path in (staging, *staging.rglob("*")):
            path.chmod(0o755 if path.is_dir() or path.name == "checkpatch.pl" else 0o644)
        require_new(destination)
        staging.rename(destination)
    return sha
