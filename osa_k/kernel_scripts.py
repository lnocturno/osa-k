"""Find the bundled Checkpatch and the selected kernel's Coccinelle rules."""

import os
from pathlib import Path

CHECKPATCH = Path(__file__).resolve().parents[1] / "vendor/checkpatch/linux/scripts/checkpatch-json.pl"


def checkpatch_script(env=os.environ):
    return CHECKPATCH


def rules_directory(env=os.environ):
    if env.get("COCCINELLE_DIR"):
        return Path(env["COCCINELLE_DIR"])
    release = env.get("TARGET_KERNEL_RELEASE") or os.uname().release
    modules = Path("/lib/modules") / release
    trees = [modules / "build", modules / "source", Path("/usr/src/kernels") / release]
    if kernel := env.get("KERNEL_BUILD"):
        trees.insert(0, Path(kernel))
    candidates = [tree / "scripts/coccinelle" for tree in trees]
    return next((path for path in candidates if path.is_dir()), candidates[0])
