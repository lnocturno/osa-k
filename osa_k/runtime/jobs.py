"""One concurrency limit for builds and native analysis in a managed run."""

from pathlib import Path
import os


def resolve_jobs(value=None):
    if value is None:
        value = os.environ.get("BUILD_JOBS")
    if value is None:
        return os.process_cpu_count() or 1
    if not str(value).isascii() or not str(value).isdecimal() or int(value) < 1:
        raise ValueError("--jobs or BUILD_JOBS must be a positive integer")
    return int(value)


def build_environment(jobs, overrides=None, *, verbose=False):
    """Build child process settings without changing the caller's environment."""
    env = dict(os.environ)
    env.update(overrides or {})
    env.update(BUILD_JOBS=str(jobs), OSA_K_DIR=str(Path(__file__).resolve().parents[2]),
               PYTHONDONTWRITEBYTECODE="1")
    if verbose:
        env["V"] = "1"
    return env
