"""Read the native event stream in input order, including repeated paths."""

from collections import Counter
from dataclasses import dataclass, field
import json
from pathlib import Path
import re

from osa_k.policy.schema import unique_object, validate

LOCATION = re.compile(r"#\d+: FILE: (.+):([1-9]\d*):")
COUNTS = {"ERROR": "errors", "WARNING": "warnings", "CHECK": "checks"}
EVENTS = {
    "input": dict(event=str, name=str),
    "diagnostic": dict(event=str, severity=str, type=str, message=str),
    "complete": dict(event=str, errors=int, warnings=int, checks=int, lines=int),
}


@dataclass
class Input:
    name: str
    diagnostics: list[dict] = field(default_factory=list)
    lines: int | None = None

    def complete(self, event):
        counts = Counter(item["severity"] for item in self.diagnostics)
        if event["lines"] < 0 or any(event[key] != counts[level] for level, key in COUNTS.items()):
            raise ValueError(f"{self.name}: diagnostics disagree with native totals")
        self.lines = event["lines"]


def restore_bytes(event, key):
    """Keep the original octets for source matching when Linux quotes non-UTF-8 text."""
    encoded = event.pop(key + "_hex")
    if key in event or not isinstance(encoded, str) or not re.fullmatch(r"[0-9a-f]+", encoded):
        raise ValueError(f"Invalid Checkpatch byte field for {key}")
    event[key] = bytes.fromhex(encoded).decode("utf-8", errors="surrogateescape")


def decode(raw):
    if not raw.endswith(b"\n"):
        raise ValueError("Truncated Checkpatch JSON line")
    event = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    kind = event.get("event") if isinstance(event, dict) else None
    if not isinstance(kind, str) or kind not in EVENTS:
        raise ValueError("Unknown Checkpatch event")
    if kind == "diagnostic" and "message_hex" in event:
        restore_bytes(event, "message")
    if kind == "input" and "name_hex" in event:
        restore_bytes(event, "name")
    validate(event, EVENTS[kind], f"Checkpatch {kind}")
    if kind == "diagnostic" and event["severity"] not in COUNTS:
        raise ValueError("Unknown Checkpatch diagnostic severity")
    return event


def read(data, expected, failures):
    """Retain the valid prefix on failure. Only complete invocations earn coverage."""
    inputs = []
    try:
        for raw in data.splitlines(keepends=True):
            event = decode(raw)
            if not inputs or inputs[-1].lines is not None:
                if (event["event"] != "input" or len(inputs) >= len(expected)
                        or event["name"] != expected[len(inputs)]):
                    wanted = expected[len(inputs)] if len(inputs) < len(expected) else "end of stream"
                    raise ValueError(f"Unexpected Checkpatch input or event, expected {wanted!r}")
                inputs.append(Input(event["name"]))
            elif event["event"] == "diagnostic":
                inputs[-1].diagnostics.append(event)
            elif event["event"] == "complete":
                inputs[-1].complete(event)
            else:
                raise ValueError(f"Missing Checkpatch completion for {inputs[-1].name}")
        completed = sum(item.lines is not None for item in inputs)
        if completed != len(expected):
            raise ValueError(f"Incomplete Checkpatch output: expected {len(expected)} completions, got {completed}")
    except (ValueError, RecursionError) as error:
        failures.append(f"Checkpatch JSON Lines: {error}")
    return inputs


def source_name(root, path):
    """Match the reported name lexically. A checkout alias cannot identify a patch input."""
    path = Path(path)
    if path.is_absolute():
        try:
            path = path.relative_to(root)
        except ValueError:
            return None
    return None if ".." in path.parts else path.as_posix()


def details(event, root):
    """Linux passes the location and quoted lines inside the diagnostic message."""
    title, *context = event["message"].rstrip("\n").split("\n")
    name = number = None
    if context and (location := LOCATION.fullmatch(context[0])):
        name = source_name(root, location[1])
        number = int(location[2])
        context.pop(0)
    return dict(severity=event["severity"].lower(), rule=event["type"], message=title,
                file=name, line=number, context=context)
