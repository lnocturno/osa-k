"""Use the same commands from a checkout, a Python module or a worker."""

import sys
from pathlib import Path

MIN_PYTHON = (3, 14)

if not __package__:
    # A worker can start in a different project, including inside a Make recipe.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    if sys.version_info < MIN_PYTHON:
        minimum = ".".join(map(str, MIN_PYTHON))
        print(f"osa-k: Python {minimum} or newer required, found {sys.version.split()[0]}", file=sys.stderr)
        return 2

    try:
        import compression.zstd  # noqa: F401
    except ImportError:
        print("osa-k: this Python build needs compression.zstd for report storage", file=sys.stderr)
        return 2

    from osa_k.cli import main as run
    return run()


if __name__ == "__main__":
    sys.exit(main())
