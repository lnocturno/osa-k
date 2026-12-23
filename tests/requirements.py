"""Dependencies of the checkout tests, including their native fixtures."""

from functools import cache
import importlib
import os
import shutil
import subprocess
import unittest

from osa_k import SCHEMA_VERSION
from osa_k.analyzers.checkpatch.spec import JSON_PP_PROBE
from osa_k.analyzers.coccicheck.workers import require_pidfd
from osa_k.analyzers.cppcheck.spec import check_version
from osa_k.kernel_scripts import checkpatch_script, rules_directory
from osa_k.reporting.metadata import probe as probe_command

CHECKPATCH = checkpatch_script()
STREAM_OPEN = rules_directory() / "api/stream_open.cocci"
SPATCH = shutil.which(os.environ.get("spatch", "spatch"))
KBUILD_TOOLS = ("bash", "readlink", "dirname", "basename", "git", "nproc", "mkdir",
                "rm", "touch", "awk", "grep", "sed", "uname", "which", "mv", "mktemp",
                "cat", "realpath", "python3")


@cache
def cppcheck_error(binary):
    if not binary:
        return "Unavailable: cppcheck"
    version = probe_command([binary, "--version"])
    if version["status"] != 0:
        return f"Cppcheck version probe failed: {version['output']}"
    try:
        check_version(version["output"])
    except ValueError as error:
        return str(error)
    return None


def requires_cppcheck(*helpers):
    reason = cppcheck_error(shutil.which("cppcheck"))
    for name in helpers:
        if not shutil.which(name):
            return unittest.skip(f"Unavailable: {name}")
    return unittest.skipIf(bool(reason), reason)


@cache
def requires_checkpatch(*helpers):
    """Keep stub-based tests independent of the native Checkpatch installation."""
    for name in ("git", "perl", *helpers):
        if not shutil.which(name):
            return unittest.skip(f"Unavailable: {name}")
    if not CHECKPATCH.is_file():
        return unittest.skip("missing bundled Checkpatch")
    missing = probe_command(["perl", *JSON_PP_PROBE])["status"] != 0
    return unittest.skipIf(missing, "Unavailable: Perl module JSON::PP")


def probe():
    tools = (*KBUILD_TOOLS, "cc", "clang", "clang-tidy", "cpp", "cppcheck", "gcc", "make", "perl", "diff", "sort", "spatch")
    paths = {tool: shutil.which(tool) for tool in tools}
    paths[CHECKPATCH.name] = shutil.which(str(CHECKPATCH))
    paths["selected_spatch"] = SPATCH
    paths["stream_open.cocci"] = str(STREAM_OPEN) if STREAM_OPEN.is_file() and STREAM_OPEN.stat().st_size else None
    errors = [f"Unavailable: {key}" for key, path in paths.items() if not path]
    if paths["perl"] and probe_command([paths["perl"], *JSON_PP_PROBE])["status"] != 0:
        errors.append("Unavailable: Perl module JSON::PP")
    if paths["cppcheck"] and (error := cppcheck_error(paths["cppcheck"])):
        errors.append(error)
    try:
        require_pidfd()
    except ValueError as error:
        errors.append(str(error))
    if paths["sort"]:
        try:
            subprocess.run([paths["sort"], "-CV"], input=b"1.2\n1.10\n", timeout=5,
                           capture_output=True, check=True)
        except (OSError, subprocess.SubprocessError) as error:
            errors.append(f"Cannot compare rule versions with sort -CV: {error}")
    for module, attribute in (("yaml", "CSafeLoader"), ("jsonschema", "Draft202012Validator")):
        try:
            getattr(importlib.import_module(module), attribute)
        except (ImportError, AttributeError) as error:
            errors.append(str(error))
    return dict(schema_version=SCHEMA_VERSION, state="incomplete" if errors else "ready",
                resources=paths, errors=errors)
