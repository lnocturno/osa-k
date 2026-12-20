"""coccicheck settings and coverage limits."""

from osa_k.policy.models import named_models


def configure(path, data, models):
    files = named_models(models)
    if files.keys() - {"macros", "iterators"}:
        raise ValueError(f"{path}: unknown model, expected macros or iterators")
    return {"files": files}


def describe(data):
    result = {"models": data["models"], "model_sources": data["model_sources"]}
    result.update(coverage_limitations=[
        "Macro bodies and _Generic associations are not exhaustively analyzed; "
        "there are no synthetic macro context checks.",
    ], limitations=[
        "Parser hints do not validate compiler attributes or ABI layout.",
        "Source scanning can include files outside the selected build.",
    ])
    return result
