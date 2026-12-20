"""Verify CSA ownership modeling before analyzing project inputs."""

from collections import Counter

from .diagnostics import findings


def self_test(ctx, directory, clang, options):
    """Require actual core and ownership findings, not only enabled checker names."""
    source = directory / "self-test.c"
    source.write_text("""
void *allocate(unsigned long) __attribute__((ownership_returns(malloc, 1)));
void release(void *) __attribute__((ownership_takes(malloc, 1)));
int null_probe(void) { int *p = 0; return *p; }
void leak_probe(void) { int *p = allocate(4); if (p) *p = 3; }
void double_probe(void) { void *p = allocate(4); release(p); release(p); }
int use_probe(void) { int *p = allocate(4); if (!p) return 0;
    *p = 3; release(p); return *p; }
""")
    plist = directory / "self-test.plist"
    log = directory / "self-test.log"
    command = [
        clang,
        "--analyze",
        *options,
        "-fno-color-diagnostics",
        "-Xclang",
        "-analyzer-output=plist-multi-file",
        str(source),
        "-o",
        str(plist),
    ]
    with log.open("w") as stream:
        status = ctx.process.run(command, stdout=stream, stderr=stream).returncode
    if status:
        raise ValueError(f"CSA self-test failed (exit {status}); see {log}")
    found = findings(plist, log.read_text(), directory)
    messages = "\n".join(row["message"] for row in found)
    if Counter(row["checker"] for row in found) != Counter(
        {"core.NullDereference": 1, "unix.Malloc": 3}
    ) or not all(
        text in messages for text in ("Potential leak", "already released", "after it is released")
    ):
        raise ValueError(f"CSA self-test did not detect all control defects; see {log}")
    return {"state": "passed", "command": command, "findings": len(found)}
