"""Find installed kernel scripts for source checks."""

import os
from pathlib import Path


def script_path(env, name):
    release = env.get("TARGET_KERNEL_RELEASE") or os.uname().release
    # Never substitute scripts from the running kernel for a different target.
    modules = Path("/lib/modules") / release
    candidates = [modules / "build/scripts" / name, modules / "source/scripts" / name,
                  Path("/usr/src/kernels") / release / "scripts" / name]
    if kernel := env.get("KERNEL_BUILD"):
        candidates.insert(0, Path(kernel) / "scripts" / name)
    if release == os.uname().release and name == "checkpatch.pl":
        managed = Path.home() / ".local/share/osa-k/bin/checkpatch.pl"
        if managed.is_symlink() and release in managed.resolve().parts:
            candidates.append(managed.resolve())
    for path in candidates:
        if name == "checkpatch.pl":
            if path.is_file() and os.access(path, os.X_OK):
                return path
        elif path.is_dir():
            return path
    return candidates[0]


def checkpatch_script(env=os.environ):
    if env.get("CHECKPATCH_PATH"):
        return Path(env["CHECKPATCH_PATH"]) / "checkpatch.pl"
    return script_path(env, "checkpatch.pl")


def rules_directory(env=os.environ):
    if env.get("COCCINELLE_DIR"):
        return Path(env["COCCINELLE_DIR"])
    return script_path(env, "coccinelle")
