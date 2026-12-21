"""Validate csa policy fields."""

import re

from osa_k.analyzers.clang_common.policy import ANCHORS, validate_origins

STANDARD_CHECKERS = ("core", "deadcode", "unix", "security.insecureAPI.UncheckedReturn")

SCHEMA = {
    "anchors": ANCHORS,
    "extra_checkers": [str],
    "external_diagnostics": [{"origin": str, "reason": str}],
}


def validate(path, policy, _settings, _project):
    validate_origins(path, policy)
    policy["checkers"] = [*STANDARD_CHECKERS, *policy.pop("extra_checkers")]
    if (len(set(policy["checkers"])) != len(policy["checkers"]) or
            any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]+", checker)
                for checker in policy["checkers"])):
        raise ValueError(f"{path}: checkers must be nonempty, unique native names")
