"""Build and read located GCC call edges for one exported C action."""

from hashlib import file_digest, sha256
import os
from pathlib import PurePosixPath
import re
import subprocess
import tempfile

from osa_k.compilation.command import compiler_output

OPTIONS = ["-fno-inline", "-fno-ipa-cp", "-fno-ipa-sra", "-fno-ipa-icf", "-fcallgraph-info"]
NODE = re.compile(r'node: \{ title: "([^"]+)" label: "([^"]+)"( shape : (?:ellipse|triangle))? \}')
EDGE = re.compile(r'edge: \{ sourcename: "([^"]+)" targetname: "([^"]+)"(?: label: "([^"]+)")? \}')


def arguments(command):
    argv = [command.arguments[0]]
    for group in command.operands():
        flag = group[0]
        if flag.startswith(("-dump", "-aux", "-fcallgraph-info", "-flto", "-fopt-info",
                            "-Xassembler", "-Wa,-a", "--coverage", "-frepo")):
            raise ValueError(f"Unsupported call graph option: {flag}")
        if not compiler_output(flag):
            argv.extend(group)
    return argv


def probe(ctx, command, folder, action):
    command.validate()
    argv = arguments(command)
    obj = folder / f"context-{command.index}.o"
    env = os.environ.copy()
    for name in ("DEPENDENCIES_OUTPUT", "SUNPRO_DEPENDENCIES"):
        env.pop(name, None)

    def invoke(args, stdout):
        with obj.with_suffix(".stderr").open("ab") as log:
            return ctx.process.run(args, cwd=command.directory, env=env, stdout=stdout, stderr=log,
                                   timeout=90, check=True)

    def preprocess(flags):
        with tempfile.TemporaryFile() as output:
            invoke([*argv, *flags, "-E"], output)
            if not output.tell():
                raise ValueError("Empty GCC preprocessor output")
            output.seek(0)
            return file_digest(output, "sha256").hexdigest()

    ctx.sources.remember(action["source"], command.source.read_bytes())
    version = invoke([argv[0], "--version"], subprocess.PIPE).stdout.decode().strip()
    if not version:
        raise ValueError("Missing GCC version")
    action["compiler"] = version.splitlines()[0]
    action["original_sha256"] = preprocess([])
    action["probe_sha256"] = preprocess(OPTIONS)
    if action["original_sha256"] != action["probe_sha256"]:
        raise ValueError("Call graph options changed the preprocessed source")
    try:
        invoke([*argv, *OPTIONS, "-c", "-o", str(obj)], subprocess.DEVNULL)
        if not obj.is_file():
            raise ValueError("Missing GCC object")
        graph = obj.with_suffix(".ci").read_bytes()
    finally:
        obj.unlink(missing_ok=True)
    ctx.sources.remember(action["source"], command.source.read_bytes())
    action["graph_sha256"] = sha256(graph).hexdigest()
    return graph


def records(lines):
    nodes, arcs = {}, []
    for line in lines:
        if edge := EDGE.fullmatch(line):
            if edge[3]:
                arcs.append(edge.groups())
            continue
        node = NODE.fullmatch(line)
        if not node or node[1] in nodes:
            raise ValueError(f"Invalid GCC graph record: {line[:120]}")
        # Special shapes represent declarations and compiler-generated nodes.
        nodes[node[1]] = None if node[3] else node[2]
    if any(caller not in nodes or callee not in nodes for caller, callee, _ in arcs):
        raise ValueError("GCC graph contains an edge without its nodes")
    return nodes, arcs


def site(label, directory):
    path, line, column = label.rsplit(":", 2)
    return PurePosixPath(os.path.normpath(directory / path)), int(line), int(column)


def edges(data, root, action):
    """Only direct calls made in this TU to an internal definition in a project header."""
    directory = PurePosixPath(action["directory"])
    source = root / action["source"]
    lines = data.decode().splitlines()
    title = re.fullmatch(r'graph: \{ title: "([^"]+)"', lines[0]) if lines else None
    if not title or lines[-1] != "}" or os.path.normpath(directory / title[1]) != str(source):
        raise ValueError("Missing or inconsistent GCC graph")
    nodes, arcs = records(lines[1:-1])
    for caller, callee, call in arcs:
        if caller == callee or not nodes.get(caller) or not nodes.get(callee):
            continue
        symbol, _, location = nodes[callee].partition("\\n")
        if callee != title[1] + ":" + symbol or not location:
            continue
        file, line, column = site(call, directory)
        if file != source or min(line, column) <= 0:
            continue
        header, row, col = site(location, directory)
        if header.suffix == ".h" and header.is_relative_to(root) and min(row, col) > 0:
            yield (str(header.relative_to(root)), row, col, symbol), dict(
                index=action["index"], source=action["source"], caller=caller, line=line, column=column)
