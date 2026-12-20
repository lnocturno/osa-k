"""Keep each driver’s outputs inside its assigned directory."""

import re
import shutil
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path


def report_section(title, lines):
    body = lines if isinstance(lines, str) else "\n".join(lines)
    return f"\n--- {title} ---\n{body.rstrip()}\n"


def show_log(path, label="Full log"):
    print(f"  {label}: {Path(path).resolve()}", file=sys.stderr, flush=True)


def build_diagnostics(path, *, failed=False):
    """Retain build/environment diagnostics with their nearby source context."""
    if not Path(path).is_file():
        return []
    lines = Path(path).read_text(errors="replace").splitlines()
    blocks = Counter()
    diagnostic = re.compile(
        r"\b(?:warning|error|fatal error):|undefined reference|"
        r"undefined symbol|\*\*\*|Skipping BTF generation",
        re.IGNORECASE,
    )
    for index, line in enumerate(lines):
        if diagnostic.search(line):
            block = [line]
            for following in range(index + 1, min(index + 5, len(lines))):
                text = lines[following]
                if (
                    not text.startswith("  ")
                    or diagnostic.search(text)
                    or re.match(r"\s+(?:CC|CHECK|LD|BTF|MODPOST|GEN)\s", text)
                ):
                    break
                block.append(text)
            blocks[tuple(block)] += 1
    result = []
    for block, count in blocks.items():
        result.extend(block)
        if count > 1:
            result.append(f"  Repeated {count} times; all occurrences are in the full log.")
    if failed and not any(
        re.search(r"error:|undefined|\*\*\*", line, re.IGNORECASE) for line in result
    ):
        result.extend(["Build failure context:", *lines[-24:]])
    return result


def copy_output(path, output=None):
    destination = output if output is not None else sys.stderr.buffer
    with Path(path).open("rb") as stream:
        shutil.copyfileobj(stream, destination)
    destination.flush()


@dataclass(frozen=True)
class Reports:
    directory: Path
    summary: Path

    def log_path(self, name, *, truncate=True):
        path = self.directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if truncate:
            path.write_bytes(b"")
        return path

    def report_summary(self, text):
        self.summary.write_text(text, encoding="utf-8")

    report_section = staticmethod(report_section)
    show_log = staticmethod(show_log)
    copy_output = staticmethod(copy_output)
