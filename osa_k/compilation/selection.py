"""Apply the same project scope to compiler inputs for all database consumers."""


def classification(path, scope, *, directories=None, source=None):
    if (path.suffix != ".c" or not scope.contains(path)
            or (directories is not None and not any(path.is_relative_to(d) for d in directories))
            or (source is not None and source != path)):
        return None
    return "selected" if scope.exclusion(path) is None else "excluded"


def select_commands(commands, scope, *, directories=None, source=None, target=None):
    selected, excluded = [], []
    local = False
    for command in commands:
        path = command.source
        if target is not None and command.target != target:
            continue
        local |= path.is_relative_to(scope.root)
        category = classification(path, scope, directories=directories, source=source)
        if category == "selected":
            command.validate()
            selected.append(command)
        elif category == "excluded":
            excluded.append(command)
    if not local:
        raise ValueError(f"Compilation database has no inputs in {scope.root}")
    return selected, excluded
