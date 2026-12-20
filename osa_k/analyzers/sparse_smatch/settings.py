"""smatch settings and coverage limits."""

OPTIONS = ("-p=kernel",)


def describe(data):
    result = {"models": data["models"]}
    result.update(options=OPTIONS,
                  limitations=["Modeling non-returning calls does not prove their "
                               "runtime behavior."])
    return result
