"""Import one Linux tree, rebuild the local script or check the committed copy."""

import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
REPOSITORY = "https://github.com/torvalds/linux.git"
SCRIPT = "scripts/checkpatch.pl"
FILES = (SCRIPT, "scripts/spelling.txt", "scripts/const_structs.checkpatch",
         "scripts/type_macros.checkpatch", "Documentation/dev-tools/checkpatch.rst")
GENERATED = "scripts/checkpatch-json.pl"


def receipt(ref, sha, files):
    if not re.fullmatch(r"[a-f0-9]{40}", sha) or not re.fullmatch(r"v\d+\.\d+|[a-f0-9]{40}", ref):
        raise ValueError("Expected a final Linux release tag or a full commit ID")
    if not ref.startswith("v") and ref != sha:
        raise ValueError("Source commit mismatch")
    lines = [f"Repository: {REPOSITORY}", f"Ref: {ref}", f"Commit: {sha}"]
    for name in FILES:
        if not files[name]:
            raise ValueError(f"Empty Linux file: {name}")
        lines.append(f"{hashlib.sha256(files[name]).hexdigest()}  {name}")
    return "\n".join(lines) + "\n"


def load_linux(tree, ref):
    def git(*args):
        return subprocess.check_output(["git", "-C", tree, *args])

    revision = f"refs/tags/{ref}" if ref.startswith("v") else ref
    sha = git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
    files = {name: git("cat-file", "blob", f"{sha}:{name}") for name in FILES}
    return files, receipt(ref, sha, files)


def load_snapshot():
    files = {name: (ROOT / "linux" / name).read_bytes() for name in FILES}
    source = (ROOT / "SOURCE").read_text()
    _, ref, sha, *_ = source.splitlines()
    if source != receipt(ref.removeprefix("Ref: "), sha.removeprefix("Commit: "), files):
        raise ValueError("Linux files disagree with SOURCE")
    return files, source


def patched(script):
    patches = sorted((ROOT / "patches").glob("*.patch"))
    if not patches:
        raise ValueError("Missing Checkpatch integration patches")
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / SCRIPT
        path.parent.mkdir()
        path.write_bytes(script)
        path.chmod(0o755)
        for patch in patches:
            subprocess.run(["git", "apply", "--whitespace=error", patch], cwd=temporary, check=True)
        return path.read_bytes()


def update(args):
    files, source = load_linux(*args.linux) if args.linux else load_snapshot()
    script = patched(files[SCRIPT])
    target = ROOT / "linux" / GENERATED
    if args.check:
        if target.read_bytes() != script or not target.stat().st_mode & 0o111:
            raise ValueError("Rebuild the bundled Checkpatch executable")
        return
    # Read every blob and apply the full series before replacing tracked files.
    if args.linux:
        for name, content in files.items():
            (ROOT / "linux" / name).write_bytes(content)
        (ROOT / "SOURCE").write_text(source)
    target.write_bytes(script)
    target.chmod(0o755)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--linux", nargs=2, metavar=("TREE", "TAG_OR_SHA"))
    mode.add_argument("--rebuild", action="store_true")
    mode.add_argument("--check", action="store_true")
    try:
        update(parser.parse_args())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Checkpatch update failed: {error}\n")
