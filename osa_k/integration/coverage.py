"""Check independent build expectations against exported and completed inputs."""

from osa_k.policy.schema import validate, validate_project_file


def source_targets(commands):
    return commands.get("build_context", {}).get("required_source_targets", [])


def validate_sources(required, targets):
    validate(required, {name: [str] for name in targets}, "required_sources")
    for target, paths in required.items():
        if len(set(paths)) != len(paths):
            raise ValueError(f"Duplicate required source for {target}")
        for path in paths:
            validate_project_file("required_sources", path)


def require_sources(target, paths, observed):
    if missing := sorted(set(paths).difference(observed)):
        raise ValueError(f"Missing required sources for {target}: " + ", ".join(missing))


def check_export_sources(export):
    required = export["producer"]["required_sources"]
    if not isinstance(required, dict) or required.keys() - export["targets"].keys():
        raise ValueError("Invalid required source targets")
    validate_sources(required, required)
    for target, paths in required.items():
        if export["scope"] in ("all", target):
            require_sources(target, paths, (source for label, source in zip(
                export["command_targets"], export["sources"], strict=True) if label == target))


def check_completed_sources(run, sources, policy, family):
    """A completed file in another target cannot satisfy the compiler obligation."""
    project = policy["project"]
    targets = source_targets(project.get("ops", {}).get("commands", {}))
    if not targets or run["selection"] != {"mode": "full"} or family == "source":
        return
    required = run["project_info"].get("required_sources")
    validate_sources(required, targets)
    if family == "compilation":
        if not run["compilation"]["manifest"]:
            raise ValueError("Required sources need a verified compiler export")
        for target, paths in required.items():
            require_sources(target, paths, (path for row in sources["compilation"]["inputs"]
                                            if row["target"] == target for path in row["sources"]))
    else:
        for target, paths in required.items():
            if project["targets"][target] == "kernel":
                require_sources(target, paths, sources["completed"] or [])
