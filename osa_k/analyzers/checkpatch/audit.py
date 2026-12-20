"""Check the distinct path and patch measurements before auditing a saved run."""


def validate_selection(run, sources):
    mode = run["selection"]["mode"]
    basis = {"full": "tracked", "files": "requested", "stdin": "unknown",
             "diff": "changed", "commits": "commits"}
    unit = "file" if mode in {"full", "files"} else "patch"
    if (mode not in basis or sources["basis"] != basis[mode] or not run["coverage"]
            or (mode in {"diff", "commits"}) != ("base" in run["selection"])
            or run["coverage"]["unit"] != unit
            or mode == "diff" and run["outcome"] == "skipped" and sources["selected"] != []
            or mode == "diff" and run["coverage"]["selected"] > 1
            or unit == "file" and sources["selected"] != sources["completed"]
            or mode == "full" and len(sources["selected"]) != run["coverage"]["selected"]):
        raise ValueError("Checkpatch input mode and coverage disagree")
