"""csa settings and coverage limits."""


def describe(data):
    result = {"models": data["models"]}
    result.update(options=["Native C driver defaults plus policy checker families; "
                           "effective list in checkers.log.",
                           "unix.DynamicMemoryModeling:Optimistic=true"], limitations=[
        "Real kernel/system headers are parsed. Policy may exclude findings located in "
        "configured kernel trees; frontend/build failures remain blocking.",
        "Ownership models may omit zero initialization, zero-size sentinels, "
        "GFP behavior, pool/cache identity or all allocator/deallocator mismatches.",
        "Array allocator sizes and conditional kstrdup_const ownership are not modeled.",
        "Each translation unit is analyzed independently; no cross-TU analysis.",
        "A complete command inventory is not exhaustive path coverage or a Clang build.",
        "The reviewed GCC-only code-generation flags removed for Clang are recorded per input.",
    ])
    return result
