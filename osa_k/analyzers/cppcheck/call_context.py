"""Reconcile native unusedFunction occurrences with verified dependency actions."""

from collections import defaultdict
from hashlib import sha256
from pathlib import Path, PurePosixPath
import shutil
import subprocess

from . import gcc_graph
from .diagnostics import read_xml
from .inputs import checks_unused

REASON = "GCC recorded a direct call to this header definition in a configured dependency."


def select(ctx, profile, names, database, evidence):
    target = ctx.settings["profiles"][profile]["target"]
    required = {ctx.root / name for name in names}
    commands = [cmd for cmd in database.commands if cmd.target == target and cmd.source in required]
    missing = required.difference(cmd.source for cmd in commands)
    evidence.update(selected=[cmd.index for cmd in commands], completed=[], actions=[],
                    missing=sorted(ctx.sources.names(missing)))
    if not database.verified:
        raise ValueError("call_context requires a verified compilation manifest")
    for path in required:
        if path.resolve() != path or ctx.scope.exclusion(path):
            raise ValueError(f"Excluded or aliased call_context source: {path}")
    if missing:
        raise ValueError(f"Missing call_context commands for {target}: " + ", ".join(evidence["missing"]))
    return commands


def definitions(rows, root, scope):
    """Match the native symbol and location. Ambiguous diagnostics cannot establish identity."""
    result = {}
    for native in rows:
        if (native["id"] != "unusedFunction" or native["severity"] != "style"
                or len(native["locations"]) != 1 or native.get("inconclusive") == "true"):
            continue
        site = native["locations"][0]
        path = root / site["file"]
        if path.suffix != ".h" or not path.is_relative_to(root) or ".." in path.parts:
            continue
        name = path.relative_to(root)
        if not scope.contains(scope.root / name) or scope.exclusion(scope.root / name):
            continue
        key = str(name), int(site["line"]), int(site.get("column", 0)), native["msg"]
        result[key] = native["symbol"] if key not in result else None
    return result


def declarations(row, findings, symbols, calls):
    action = dict(profile=row["profile"], target=row["target"], batch=1)
    for index, finding in enumerate(findings):
        if (finding["action"] != action or finding["rule"] != "unusedFunction"
                or finding["severity"] != "style" or finding["context"]):
            continue
        site = finding["file"], finding["line"], finding["column"]
        symbol = symbols.get((*site, finding["message"]))
        if symbol and (edges := calls.get((*site, symbol))):
            yield index, dict(scope="call_context", rule="unusedFunction", reason=REASON,
                              file=site[0], line=site[1], column=site[2], symbol=symbol,
                              profile=row["profile"], target=row["target"], calls=edges)


def remember_headers(ctx, symbols):
    for header in {key[0] for key in symbols}:
        ctx.sources.remember(header, (ctx.root / header).read_bytes())


def record_calls(ctx, command, folder, evidence, calls):
    action = dict(index=command.index, source=str(command.source.relative_to(ctx.root)),
                  directory=str(command.directory), arguments=list(command.arguments))
    evidence["actions"].append(action)
    graph = gcc_graph.probe(ctx, command, folder, action)
    for (header, line, column, symbol), edge in gcc_graph.edges(graph, PurePosixPath(ctx.root), action):
        path = (ctx.root / header).resolve(strict=True)
        if not path.is_relative_to(ctx.root):
            continue
        name = str(path.relative_to(ctx.root))
        if name != header:
            content = path.read_bytes()
            ctx.sources.remember(header, content)
            ctx.sources.remember(name, content)
            evidence["aliases"][header] = name
        calls[name, line, column, symbol].append(edge)
    evidence["completed"].append(command.index)


def reconcile(ctx, batch, matches):
    # The primary assessment has already validated progress, checker reports and native exit.
    if batch.get("tool_messages") or batch.get("unexplained_advice"):
        return
    count = 0
    for index, declaration in matches:
        finding = ctx.findings.rows[index]
        if finding["suppressed"]:
            continue
        key = ctx.findings.declare(f"call_context/{index}", declaration)
        finding.update(matches=[key], suppressed=True, reason=REASON)
        count += 1
    if count:
        item = next(d for d in batch["diagnostics"] if d["id"] == "unusedFunction" and d["severity"] == "style")
        item["advisory"] += count
        batch["advisories"] += count
        batch["findings"] -= count
        batch["status"] = int(bool(batch["findings"]))
        batch["call_context_reason"] = REASON
        if not batch["findings"] and batch["native_status"]:
            batch["native_status_reason"] = "validated direct calls in dependencies"


def analyze(ctx, plan, database, result):
    if not plan.call_context or not checks_unused(ctx.rules, plan.target):
        return
    if any(row["state"] != "complete" for row, _ in plan.batches):
        return
    row = next(item for item in ctx.sources.compilations if item["profile"] == plan.name)
    batch = plan.batches[0][0]
    folder = Path(batch["directory"])
    evidence = dict(root=str(ctx.root), directory=folder.name, options=gcc_graph.OPTIONS, aliases={})
    row["call_context"] = evidence
    calls = defaultdict(list)
    try:
        with ctx.measure("call_context"):
            commands = select(ctx, plan.name, plan.call_context, database, evidence)
            saved = folder.parent / "context-database.json"
            if ctx.compilation.origin == "supplied" and not saved.exists():
                shutil.copyfile(database.path, saved)
            xml = (folder / "analysis.xml").read_bytes()
            evidence["xml_sha256"] = sha256(xml).hexdigest()
            symbols = definitions(read_xml(xml), PurePosixPath(ctx.root), ctx.scope)
            remember_headers(ctx, symbols)
            for command in commands:
                record_calls(ctx, command, folder, evidence, calls)
            remember_headers(ctx, symbols)
            reconcile(ctx, batch, declarations(row, ctx.findings.rows, symbols, calls))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        result["failures"].append(f"{plan.name} call_context: {error}")
