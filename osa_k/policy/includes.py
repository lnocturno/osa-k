"""Project header declarations shared by native analyzer families."""

from .schema import validate, validate_paths


def parse(field, includes, targets):
    validate(includes, [dict], field)
    optional = {"source_dirs": [str]}
    if field == "clang_includes":
        optional.update(targets=[str], builtin_headers=bool)
    headers = set()
    for index, item in enumerate(includes):
        location = f"{field}[{index}]"
        schema = {"path": str, "reason": str}
        schema.update({key: value for key, value in optional.items() if key in item})
        validate(item, schema, location)
        validate_paths(location, [item["path"]])
        if item["path"] == "." or item["path"] in headers:
            raise ValueError(f"{location}: expected unique project-relative file paths")
        headers.add(item["path"])
        if "targets" in item:
            names = item["targets"]
            if not names or len(set(names)) != len(names) or set(names) - targets.keys():
                raise ValueError(f"{location}.targets: expected unique declared compilation targets")
        if "source_dirs" in item:
            directories = item["source_dirs"]
            validate_paths(f"{location}.source_dirs", directories)
            if not directories or len(set(directories)) != len(directories):
                raise ValueError(f"{location}.source_dirs: expected a nonempty list of unique directories")
    return tuple(includes)


def activate(headers, scope, target):
    """Exclude inactive subtrees before checking or hashing any model files."""
    for header in headers:
        if "source_dirs" in header:
            active = [d for d in header["source_dirs"] if not scope.excludes(d)]
            header = dict(header, active_source_dirs=active)
        if "targets" in header:
            active = [t for t in header["targets"] if target in (None, "all", t)]
            header = dict(header, active_targets=active)
        yield header


def matching(headers, root, source, target):
    """Match the primary source of each action, keeping declaration order."""
    for header in headers:
        targets = header.get("active_targets")
        if targets is not None and (not targets or (source is not None and target not in targets)):
            continue
        directories = header.get("active_source_dirs")
        if directories is None or any(
            source is None or source.parent.is_relative_to(root / directory)
            for directory in directories
        ):
            yield header
