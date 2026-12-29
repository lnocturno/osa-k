"""Register the coccicheck analyzer."""

from osa_k.analyzers.spec import AnalyzerSpec, PolicySpec


def run(ctx, selection):
    from .driver import execute

    return execute(ctx, selection)


def probe(ctx, selection):
    import contextlib
    from .iterators import definitions
    from .model import macro_file
    from .rules import select_rules
    from .workers import require_pidfd

    require_pidfd()
    spatch = ctx.process.analyzer
    if not spatch:
        return {}

    with contextlib.chdir(ctx.root):
        rules, _ = select_rules(ctx, spatch, selection.rule)
        builtins = set()
        for rule, options in rules:
            ctx.sources.remember(f"rule/{rule.stem}", rule.read_bytes())
            ctx.sources.remember(f"options/{rule.stem}", options)
            source, _ = macro_file(ctx, spatch, options)
            builtins.add(source.absolute())
        for path in sorted(builtins):
            ctx.sources.remember(f"builtin/{path}", path.read_bytes())
        catalog = ctx.settings["files"].get("iterators")
        if catalog and (entries := definitions(ctx.root, ctx.root / catalog)):
            ctx.sources.remember("iterators", entries)
            ctx.process.helper("cpp")
    return {"rules": len(rules), "builtins": sorted(map(str, builtins))}


def policy_spec():
    from . import policy, settings
    from .exceptions import inventory

    return PolicySpec(policy.SCHEMA, policy.validate, models=True, configure=settings.configure,
                      defaults={"source_macros": []},
                      describe=settings.describe, inventory=inventory)


SPEC = AnalyzerSpec(
    "coccicheck", run, "source", description="Coccinelle semantic patches",
    binary="spatch", override="spatch",
    probe=probe, resources=("rules", "builtins", "cpp-for-iterators", "sort-for-versioned-rules"),
    extra_probes=("cpp", "python3"),
    selectors=("full", "file", "rule"), coverage_units=("rule",),
    policy=policy_spec,
)
