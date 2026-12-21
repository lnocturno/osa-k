"""clang-tidy settings and coverage limits."""


API_OPTIONS = {
    "string_compare_functions": "bugprone-suspicious-string-compare.StringCompareLikeFunctions",
    "checked_functions": "bugprone-unused-return-value.CheckedFunctions",
}


def extend_options(options, native, additions):
    """Both native options use semicolon lists, including their built-in entries."""
    for name, entries in additions.items():
        original = native.get(name)
        if not isinstance(original, str):
            raise ValueError(f"Missing native clang-tidy API option: {name}")
        options[name] = ";".join([original, *entries] if original else entries)


def describe(data):
    result = {"models": data["models"]}
    result.update(options=data["extensions"], limitations=[
        "Real configured headers are parsed; standard checks include project additions and omissions.",
        "CSA checks are not duplicated. No automatic fixes or source rewriting.",
        "Kernel findings are retained separately; frontend/build failures still block.",
        "Native NOLINT omits diagnostics before export; declaration counts are not hit counts.",
        "Each input records GCC-only flags and -Werror removed for analysis. "
        "The project build keeps its original flags.",
        "Native unused-result and comparison checks recognize the configured APIs; "
        "this is not an allocation-ownership model or coverage of every wrapper.",
    ])
    return result
