"""Construct the CSA checker inventory and per-input Clang commands."""

OWNERSHIP = ["-Xclang", "-analyzer-config", "-Xclang", "unix.DynamicMemoryModeling:Optimistic=true"]


def analyzer_options(policy):
    # Keep the native C driver defaults and require the policy checker families.
    # The effective list is retained because defaults can change with Clang.
    return ["-Xclang", "-analyzer-checker=" + ",".join(policy["checkers"]), *OWNERSHIP]


def analyze(clang, entry, options, plist):
    return [
        clang,
        "--analyze",
        *entry["arguments"],
        *options,
        "-fno-color-diagnostics",
        "-Xclang",
        "-analyzer-output=plist-multi-file",
        "-o",
        str(plist),
    ]


def list_checkers(clang, options, directory):
    return [
        clang,
        "--analyze",
        *options,
        "-Xclang",
        "-analyzer-list-enabled-checkers",
        "-x",
        "c",
        "/dev/null",
        "-o",
        str(directory / "checkers.plist"),
    ]
