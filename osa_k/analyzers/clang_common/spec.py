"""Select and probe compilation profiles shared by both Clang drivers."""


def probe(ctx, selection):
    from .compilation import prepare_inputs

    if ctx.compilation.database:
        prepare_inputs(ctx, ctx.policy.name, {"failures": []}, selection)
    return {}


def profiles(project, resolved, arguments):
    target = (arguments.scope or "all")
    if target != "all" and target not in project.ops.targets:
        raise ValueError(f"Invalid compilation scope: {target}")
    return {target: {"target": target}}
