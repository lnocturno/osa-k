"""Validate csa policy fields."""

import re

from osa_k.analyzers.clang_common.policy import ANCHORS, validate_origins

SCHEMA = {
    "anchors": ANCHORS,
    "checkers": [str],
    "external_diagnostics": [{"origin": str, "reason": str}],
}


def validate(path, policy, _settings, _project):
    validate_origins(path, policy)
    if (not policy["checkers"] or len(set(policy["checkers"])) != len(policy["checkers"]) or
            any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]+", checker)
                for checker in policy["checkers"])):
        raise ValueError(f"{path}: checkers must be nonempty, unique native names")
