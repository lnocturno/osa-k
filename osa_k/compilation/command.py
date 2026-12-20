"""A compiler action with its original argv and normalized source identity."""

from dataclasses import dataclass
from pathlib import Path
import re
import shlex

OUTPUT_PAIRS = {"-o", "-MF", "-MT", "-MQ", "-MJ"}
PAIRED_FLAGS = OUTPUT_PAIRS | {
    "-I", "-isystem", "-iquote", "-idirafter", "-include", "-imacros",
    "-D", "-U", "-x", "-target", "--target", "--sysroot", "-isysroot", "-B", "--param",
    "-Xassembler", "-Xlinker", "-Xpreprocessor",
}


def gcc_parameter(group):
    """Read the assignment while retaining the original spelling in the group."""
    if group[0] == "--param":
        return group[1]
    if group[0].startswith("--param="):
        return group[0].removeprefix("--param=")
    return None


def compiler_output(arg):
    """Recognize only dependency forms we can remove without losing other flags."""
    if arg.startswith(("-opt-", "-object-", "-objc", "-openmp", "-offload")):
        raise ValueError(f"Unsupported compiler option: {arg}")
    if (arg in OUTPUT_PAIRS or arg in {"-c", "-MD", "-MMD", "-MP"}
            or arg.startswith(("-MF", "-MT", "-MQ", "-MJ", "-o"))
            or re.fullmatch(r"-Wp,-MM?D,[^,]+", arg)):
        return True
    if arg.startswith("-Wp,") and any(part.startswith("-M") for part in arg.split(",")[1:]):
        raise ValueError(f"Ambiguous dependency options: {arg}")
    # GCC can derive the output name from the source even without a file= option.
    option, _, value = arg.partition("=")
    if (option == "-fdiagnostics-format" and value.endswith("-file")
            or option in {"-fdiagnostics-add-output", "-fdiagnostics-set-output"}
            and (value.partition(":")[0] != "text" or "file=" in value)):
        raise ValueError(f"Unsupported diagnostic output: {arg}")
    if arg.startswith(("-M", "-fplugin", "-save-temps", "--save-temps", "-fprofile-generate",
                       "-fprofile-arcs", "-ftest-coverage", "-gsplit-dwarf", "-fdiagnostics-file",
                       "-ftime-trace", "-serialize-diagnostics", "--dependencies", "--user-dependencies",
                       "-Xpreprocessor", "-emit-llvm", "-fstack-usage", "-fdump-")):
        raise ValueError(f"Unsupported compiler action or side output: {arg}")
    return False


def argument_groups(arguments, source):
    """Group options with their operands, excluding the compiler executable."""
    argv = iter(arguments)
    for arg in argv:
        if arg in PAIRED_FLAGS:
            value = next(argv, None)
            if value is None:
                raise ValueError(f"Missing compiler operand for {arg}: {source}")
            group = (arg, value)
        else:
            group = (arg,)
        parameter = gcc_parameter(group)
        if parameter is not None and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*=[^\s=]+", parameter):
            raise ValueError(f"Expected --param NAME=VALUE for {source}, got {parameter!r}")
        yield group


@dataclass(frozen=True)
class CompileCommand:
    directory: Path
    source: Path
    arguments: tuple[str, ...]
    index: int = 0
    target: str | None = None

    @staticmethod
    def fields(row):
        if not isinstance(row, dict):
            raise ValueError("Expected a compiler action object")
        directory, source = row.get("directory"), row.get("file")
        if not isinstance(directory, str) or "\0" in directory or not Path(directory).is_absolute():
            raise ValueError(f"Expected an absolute compiler directory: {directory}")
        if not isinstance(source, str) or "\0" in source or not source.strip():
            raise ValueError("Missing compiler input file")
        argv = row.get("arguments")
        if argv is None and isinstance(row.get("command"), str):
            argv = shlex.split(row["command"])
        if not isinstance(argv, list) or not argv or not all(
            isinstance(arg, str) and arg and "\0" not in arg for arg in argv
        ):
            raise ValueError(f"Invalid compiler action for {source}")
        return directory, source, argv

    @classmethod
    def parse(cls, row, *, index=0):
        directory, source, argv = cls.fields(row)
        directory = Path(directory).resolve()
        return cls(directory, (directory / source).resolve(), tuple(argv), index)

    def as_entry(self):
        return {"directory": str(self.directory), "file": str(self.source),
                "arguments": list(self.arguments)}

    def operands(self):
        """Keep paired flags together so their values cannot be mistaken for inputs."""
        argv = iter(self.arguments)
        executable = next(argv)
        if Path(executable).name in {"ccache", "sccache"}:
            executable = next(argv, "")
        if not executable or executable.startswith("-"):
            raise ValueError(f"Missing compiler executable for {self.source}")
        return argument_groups(argv, self.source)

    def validate(self):
        inputs = []
        for arg, *_ in self.operands():
            compiler_output(arg)
            if arg.startswith("@") or arg in {
                "-E", "-S", "-M", "-MM", "-fsyntax-only", "--analyze", "-Xclang", "-Xanalyzer", "--"
            }:
                raise ValueError(f"Unsupported compiler action/indirection {arg}: {self.source}")
            if not arg.startswith("-"):
                inputs.append((self.directory / arg).resolve())
        if inputs != [self.source]:
            raise ValueError(f"Expected exactly one compiler input {self.source}, got {inputs}")
        if not self.directory.is_dir() or not self.source.is_file():
            raise ValueError(f"Missing compiler directory or source: {self.directory}, {self.source}")
