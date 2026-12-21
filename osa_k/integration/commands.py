"""Fixed ProjectOps argument vectors. Projects own their build commands."""

from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys

from osa_k.policy.schema import unique_object, validate, validate_paths
from osa_k.runtime import process

OPERATIONS = {
    "build_context": (),
    "compile_commands": ("scope", "output", "log"),
    "kbuild_check": ("checker", "log", "module"),
}


def validate_arguments(name, command, location):
    if not command or any("\0" in token for token in command):
        raise ValueError(f"{location}: expected a nonempty argument vector")
    fields = set()
    for index, token in enumerate(command):
        if "{" not in token and "}" not in token:
            continue
        match = re.fullmatch(r"([^{}]*=)?\{([a-z]+)\}", token)
        if not index or not match or match[2] not in OPERATIONS[name]:
            raise ValueError(f"{location}: invalid argument template {token!r}")
        fields.add(match[2])
    required = set(OPERATIONS[name])
    if name == "kbuild_check":
        required -= {"log", "module"}
    if missing := required - fields:
        raise ValueError(f"{location}: missing arguments {sorted(missing)}")


def validate_commands(commands):
    if not commands or commands.keys() - OPERATIONS.keys():
        raise ValueError(f"Expected registered ProjectOps commands, got {sorted(commands)}")
    for name, spec in commands.items():
        location = f"ops.commands.{name}"
        schema = {"command": [str]}
        if name == "build_context" and isinstance(spec, dict) and "required_source_targets" in spec:
            schema["required_source_targets"] = [str]
        if isinstance(spec, dict) and "lock" in spec:
            schema["lock"] = str
        validate(spec, schema, location)
        if "lock" in spec:
            validate_paths(location + ".lock", [spec["lock"]])
            if spec["lock"] == "." or "\0" in spec["lock"]:
                raise ValueError(f"{location}: expected a lock file")
        validate_arguments(name, spec["command"], location)


def expand(command, arguments):
    argv = []
    for token in command:
        if token == "{checker}":
            argv.extend(arguments["checker"])
        elif "{" in token:
            prefix, _, field = token.partition("{")
            value = arguments[field[:-1]]
            if isinstance(value, list):
                value = shlex.join(value)
                # GNU Make expands dollar references even inside shell quotes.
                if prefix == "CHECK=" and Path(command[0]).name in {"make", "gmake"}:
                    value = value.replace("$", "$$")
            argv.append(prefix + value)
        else:
            argv.append(token)
    return argv


@contextmanager
def build_lock(root, name):
    if not name:
        yield ()
        return
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"ProjectOps lock outside project: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield (lock.fileno(),)


def call(ops, name, args):
    spec = ops.commands[name]
    command = expand(spec["command"], args)
    with build_lock(ops.root, spec.get("lock")) as descriptors:
        options = dict(cwd=ops.root, env=ops.environment, pass_fds=descriptors, cancel_timeout=5)
        stdout = sys.stderr if ops.redirect_stdout else None
        if name == "build_context":
            stdout = subprocess.PIPE
        result = process.run(command, stdout=stdout, **options)
    if result.returncode:
        raise ValueError(f"ProjectOps.{name}: command exited {result.returncode}")
    if name == "build_context":
        return json.loads(result.stdout, object_pairs_hook=unique_object)
