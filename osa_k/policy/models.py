"""Validate references to project-owned model files."""

from pathlib import Path


def take_models(data, path):
    models = data.pop("models", [])
    if not isinstance(models, list):
        raise ValueError(f"{path}: expected a list of models")
    for model in models:
        if not isinstance(model, dict) or not isinstance(model.get("path"), str):
            raise ValueError(f"{path}: invalid model")
        file = Path(model["path"])
        if not file.name or file.is_absolute() or ".." in file.parts or not model.get("reason"):
            raise ValueError(f"{path}: expected a project-relative model path and reason")
    return models


def named_models(models):
    result = {}
    for model in models:
        name = model.get("name")
        if not isinstance(name, str) or not name or name in result:
            raise ValueError(f"Missing or duplicate model name for {model['path']}")
        result[name] = model["path"]
    return result
