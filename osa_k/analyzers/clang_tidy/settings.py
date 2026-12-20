"""clang-tidy settings and coverage limits."""


def configure(path, data, models):
    options = data.pop("api_options")
    if not isinstance(options, dict) or not all(isinstance(v, str) for v in options.values()):
        raise ValueError(f"{path}: invalid api_options")
    return {"api_options": options}


def describe(data):
    result = {"models": data["models"]}
    result.update(options=data["api_options"], limitations=[
        "Real configured headers are parsed; only the explicit checks in policy run.",
        "CSA checks are not duplicated. No automatic fixes or source rewriting.",
        "Kernel findings are retained separately; frontend/build failures still block.",
        "Native NOLINT omits diagnostics before export; declaration counts are not hit counts.",
        "Each input records GCC-only flags and -Werror removed for analysis. "
        "The project build keeps its original flags.",
        "Native unused-result and comparison checks recognize the configured APIs; "
        "this is not an allocation-ownership model or coverage of every wrapper.",
    ])
    return result
