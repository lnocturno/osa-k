"""Derive Cppcheck's target and compiler builtins from real compiler commands."""

import json
import os
import re
import subprocess
import xml.etree.ElementTree as ET

from osa_k.compilation.command import compiler_output
from osa_k.compilation.headers import probe_command
from osa_k.runtime.files import write_record

FEATURE = re.compile(r"\b(__has_attribute|__has_builtin)\s*\(\s*([A-Za-z_]\w*)\s*\)")
DEFINE = re.compile(r"^#define (\S+) ?(.*)$", re.MULTILINE)
SIZES = {"short": "SHORT", "int": "INT", "long": "LONG", "long-long": "LONG_LONG",
         "float": "FLOAT", "double": "DOUBLE", "long-double": "LONG_DOUBLE",
         "pointer": "POINTER", "size_t": "SIZE_T", "wchar_t": "WCHAR_T"}


def features(paths):
    result = set()
    for path in paths:
        text = path.read_text(errors="replace")
        if "__has_" not in text:
            continue
        for line in text.splitlines():
            if "__has_" not in line or re.match(r"\s*#\s*define\s+__has_(attribute|builtin)\b", line):
                continue
            result.update(FEATURE.findall(line))
    return sorted(result)


def platform(macros):
    """Reject missing sizes rather than silently using the analyzer host ABI."""
    result = {"default-sign": "u" if "__CHAR_UNSIGNED__" in macros else "s",
              "char_bit": int(macros["__CHAR_BIT__"]),
              "sizeof": {key: int(macros[f"__SIZEOF_{macro}__"])
                         for key, macro in SIZES.items()}}
    # The companion compiler assertion verifies this independently of Cppcheck.
    result["sizeof"]["bool"] = 1
    if result["char_bit"] <= 0 or any(size <= 0 for size in result["sizeof"].values()):
        raise ValueError("Invalid compiler type widths")
    return result


def write_platform(path, value):
    root = ET.Element("platform")
    for key in ("default-sign", "char_bit"):
        ET.SubElement(root, key).text = str(value[key])
    sizes = ET.SubElement(root, "sizeof")
    for key, size in value["sizeof"].items():
        ET.SubElement(sizes, key).text = str(size)
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def byte_order(macros):
    """Derive Linux bitfield selectors from the compiler, including cross builds."""
    def value(key):
        seen = set()
        while key in macros and key not in seen:
            seen.add(key)
            key = macros[key]
        return int(re.sub(r"[UL]+$", "", key), 0)

    order = value("__BYTE_ORDER__")
    for selected, opposite in (("LITTLE", "BIG"), ("BIG", "LITTLE")):
        if order == value(f"__ORDER_{selected}_ENDIAN__"):
            return [f"-D__{selected}_ENDIAN={order}", f"-D__{selected}_ENDIAN_BITFIELD=1",
                    f"-U__{opposite}_ENDIAN", f"-U__{opposite}_ENDIAN_BITFIELD"]
    raise ValueError("Unsupported compiler byte order")


class CompilerContext:
    """Cache probes and enforce a single platform across one profile."""

    def __init__(self, directory, paths, *, kernel=False, source_macros=()):
        self.directory = directory
        self.kernel = kernel
        self.source_macros = set(source_macros)
        self.features = features(paths)
        self.contexts = {}
        self.target = None

    def run(self, command, cwd, source, stem):
        path = self.directory / (stem + ".json.zst")
        record = dict(command=command, directory=str(cwd), source=source, status=None)
        try:
            env = {k: v for k, v in os.environ.items()
                   if k not in {"DEPENDENCIES_OUTPUT", "SUNPRO_DEPENDENCIES"}}
            result = subprocess.run(command, input=source, cwd=cwd, capture_output=True, env=env,
                                    text=True, timeout=60)
            record.update(status=result.returncode, stdout=result.stdout, stderr=result.stderr)
            if result.returncode:
                raise ValueError(f"Compiler context probe failed: {path}")
        finally:
            write_record(path, record)
        return result.stdout

    def get(self, entry):
        command = probe_command(entry)
        cwd = str(entry.directory)
        key = (cwd, *(entry.arguments if self.source_macros else command))
        if key in self.contexts:
            return self.contexts[key]
        name = f"compiler-{len(self.contexts) + 1}"
        output = self.run([*command, "-dM", "-E", "-x", "c", "-"], cwd, "", name + "-builtins")
        macros = dict(DEFINE.findall(output))
        target = platform(macros)
        if self.target is not None and self.target != target:
            raise ValueError(f"Mixed compiler ABIs in one profile at command {entry.index} "
                             f"({entry.source}). Analyze them separately.")
        self.run([*command, "-fsyntax-only", "-x", "c", "-"], cwd,
                 '_Static_assert(sizeof(_Bool) == 1, "unsupported bool size");\n', name + "-abi")
        self.target = target
        source = "".join(f"OSA_K_FEATURE_{i} {query}({value})\n"
                         for i, (query, value) in enumerate(self.features))
        output = self.run([*command, "-E", "-P", "-x", "c", "-"], cwd, source, name + "-features")
        values = dict(re.findall(r"^OSA_K_FEATURE_(\d+) (\d+)$", output, re.MULTILINE))
        if len(values) != len(self.features):
            raise ValueError(f"Incomplete compiler feature results: {name}-features.json.zst")
        # Token-paste dispatch keeps only compiler-probed literal queries supported.
        definitions = [f"-D{key}={value}" for key, value in macros.items()]
        extra = byte_order(macros) if self.kernel else []
        if self.source_macros:
            # Probe only declared names. Importing every macro from a real TU replaces
            # program declarations and changes the code the analyzer is meant to see.
            entry.validate()
            argv = [entry.arguments[0], *(arg for group in entry.operands()
                                          if not compiler_output(group[0]) for arg in group), "-dM", "-E"]
            output = self.run(argv, cwd, "", name + "-source")
            extra.extend(f"-D{key}={value}" for key, value in DEFINE.findall(output)
                         if key.partition("(")[0] in self.source_macros)
        definitions.extend(extra)
        for query in sorted({query for query, _ in self.features}):
            definitions.append(f"-D{query}(x)=OSA_K_FEATURE{query}_##x")
        feature_values = []
        for i, (query, value) in enumerate(self.features):
            definitions.append(f"-DOSA_K_FEATURE{query}_{value}={values[str(i)]}")
            feature_values.append({"query": query, "argument": value, "value": int(values[str(i)])})
        version = self.run([command[0], "--version"], cwd, "", name + "-version").splitlines()[0]
        stdc = re.sub(r"[UL]+$", "", macros.get("__STDC_VERSION__", "0"))
        standard = {"0": "c89", "199409": "c89", "199901": "c99", "201112": "c11",
                    "201710": "c17", "202000": "c23", "202311": "c23"}.get(stdc)
        if standard is None:
            raise ValueError(f"Unsupported C standard: {stdc}")
        context = {"id": name, "compiler": version, "command": command, "directory": cwd,
                   "platform": target, "standard": standard, "features": feature_values,
                   "definitions": definitions, "target_definitions": extra}
        self.contexts[key] = context
        return context

    def batch_records(self, inputs):
        contexts = {}
        for item in inputs:
            context = self.get(item.entry)
            contexts[context["id"]] = context
        return [self.record(context) for context in contexts.values()]

    @staticmethod
    def record(context):
        return {key: value for key, value in context.items() if key != "definitions"}

    def save(self):
        if self.target is None:
            raise ValueError("No compiler target context collected")
        path = self.directory / "platform.xml"
        write_platform(path, self.target)
        records = [self.record(row) for row in self.contexts.values()]
        (self.directory / "compiler-context.json").write_text(json.dumps(records, indent=2) + "\n")
