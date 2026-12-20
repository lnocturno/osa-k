"""Read compilation databases without collapsing repeated source configurations."""

import json

from osa_k.policy.schema import unique_object
from .command import CompileCommand


def parse_database(data, path):
    return parse_entries(json.loads(data, object_pairs_hook=unique_object), path)


def parse_entries(entries, path):
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"Empty or invalid compilation database: {path}")
    commands = []
    for index, row in enumerate(entries):
        try:
            commands.append(CompileCommand.parse(row, index=index))
        except ValueError as error:
            raise ValueError(f"{path}[{index}]: {error}") from error
    return commands
