"""Select the same project sources in file, tree and patch modes."""

import fnmatch
import os
import subprocess
from functools import cached_property
from pathlib import Path

from osa_k.policy.schema import validate_literal_directory


def enabled(rule):
    condition = rule["unless_env"]
    if not condition:
        return False
    variable, value = condition.split("=", 1)
    return os.environ.get(variable) == value


def git_names(root: Path, *args: str, env=None) -> list[str]:
    data = subprocess.check_output(["git", "-C", str(root), *args], env=env)
    return [os.fsdecode(name) for name in data.split(b"\0") if name]


def submodule_environment(root):
    """Let Git discover the nested worktree and index independently of the parent."""
    local = subprocess.check_output(["git", "-C", str(root), "rev-parse", "--local-env-vars"], text=True)
    env = os.environ.copy()
    for key in local.splitlines():
        # Git also preserves command-scope configuration when entering another repository.
        if key not in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"):
            env.pop(key, None)
    return env


def escape(directory):
    return "".join("[" + char + "]" if char in "[*?" else char for char in directory)


class Scope:
    def __init__(self, root, policy, *, effective=None):
        self.root = root.resolve() if effective is None else root
        self.policy = policy
        self.exclusion_reasons = {}
        self.submodules = []
        if effective is not None:
            self.excluded = effective
            self.exclusion_reasons = dict.fromkeys(effective, "Recorded exclusion")
            self.declared_exclusions = self.exclusion_reasons
            return
        for rule in policy["exclude_directories"]:
            if not enabled(rule):
                self.exclusion_reasons.setdefault(rule.get("path") or rule["glob"], rule["reason"])
            elif rule["submodule"]:
                self.submodules.append(rule)
        self.declared_exclusions = dict(self.exclusion_reasons)
        variable = policy["extra_exclusions_env"]
        for directory in os.environ.get(variable, "").split():
            # Resolving an absolute path can erase a wildcard followed by "..".
            validate_literal_directory(variable, directory)
            path = Path(directory)
            if path.is_absolute():
                try:
                    path = path.resolve().relative_to(self.root)
                except ValueError:
                    continue
            if path.parts and ".." not in path.parts:
                name = path.as_posix()
                validate_literal_directory(variable, name)
                self.exclusion_reasons.setdefault(name, variable)
        self.excluded = list(self.exclusion_reasons)

    def invalid_roots(self):
        roots = (self.root / name for name in self.policy["source_roots"] if not self.excludes(name))
        return [path for path in roots if not path.is_dir() or path.resolve() != path]

    def directory_exclusion(self, path, *, declared_only=False):
        """Match exact project subtrees or an explicit recursive directory glob."""
        path = Path(os.path.normpath(path))
        if path.is_absolute():
            if not path.is_relative_to(self.root):
                return None
            path = path.relative_to(self.root)
        if ".." in path.parts:
            return None
        reasons = self.declared_exclusions if declared_only else self.exclusion_reasons
        for directory, reason in reasons.items():
            if directory.startswith("**/"):
                if f"/{directory[3:]}/" in f"/{path.as_posix()}/":
                    return reason
            elif path.is_relative_to(directory):
                return reason
        return None

    def excludes(self, path):
        return self.directory_exclusion(path) is not None

    def exclusion(self, path, *, declared_only=False):
        """Return the matching policy reason for a resolved absolute path."""
        if path.is_relative_to(self.root):
            name = path.relative_to(self.root).as_posix()
            for rule in self.policy["exclude_files"]:
                if fnmatch.fnmatchcase(name, rule["glob"]):
                    return rule["reason"]
        return self.directory_exclusion(path, declared_only=declared_only)

    def contains(self, path):
        """Check source roots and suffixes before applying policy exclusions."""
        try:
            name = path.relative_to(self.root).as_posix()
        except ValueError:
            return False
        return (
            any(d == "." or name.startswith(d + "/") for d in self.policy["source_roots"])
            and path.suffix in self.policy["source_suffixes"]
        )

    def input_exclusion(self, path):
        """Both the requested name and its destination must be eligible inputs."""
        absolute = Path(os.path.abspath(path))
        resolved = path.resolve()
        for candidate in (absolute, resolved):
            if reason := self.exclusion(candidate):
                return reason
            if not self.contains(candidate):
                return "Outside the configured analysis roots or suffixes"
        return None

    def includes(self, path):
        return self.input_exclusion(path) is None

    def diagnostic_exclusion(self, locations):
        """An unowned dependency can still participate in a project diagnostic."""
        reasons = []
        for path in locations:
            if path is None or not path.is_relative_to(self.root):
                return None
            reason = self.exclusion(path)
            if not reason and not self.contains(path):
                reason = next((rule["reason"] for rule in self.policy["diagnostic_dependencies"]
                               if path.is_relative_to(self.root / rule["directory"])), None)
            if not reason:
                return None
            reasons.append(reason)
        return "; ".join(dict.fromkeys(reasons)) or None

    def pathspecs(self, *, exclusions=True):
        specs = []
        for directory in self.policy["source_roots"]:
            prefix = "" if directory == "." else escape(directory) + "/"
            specs.extend(f":(top){prefix}*{suffix}" for suffix in self.policy["source_suffixes"])
        for rule in self.submodules:
            specs.append(":(top,literal)" + rule["path"])
        if not exclusions:
            return specs
        specs.extend(f":(top,exclude){rule['glob']}" for rule in self.policy["exclude_files"])
        for directory in self.excluded:
            if directory.startswith("**/"):
                pattern = "**/" + escape(directory[3:])
                specs.extend((f":(top,exclude,glob){pattern}", f":(top,exclude,glob){pattern}/**"))
            else:
                specs.append(":(top,exclude,literal)" + directory)
        return specs

    def source_names(self, *, untracked=False):
        """List names before policy exclusions, including declarations outside active scope."""
        roots = self.policy["source_roots"]
        # A literal dot pathspec matches no tracked file. An empty pathspec list
        # at the repository root includes both top-level and nested files.
        specs = [] if "." in roots else [":(top,literal)" + path for path in roots]
        options = ["--others", "--exclude-standard"] if untracked else []
        return git_names(self.root, "ls-files", "--cached", *options, "-z", "--", *specs)

    @cached_property
    def names(self):
        root = self.root
        names = self.source_names()
        env = submodule_environment(root) if self.submodules else None
        for rule in self.submodules:
            submodule = root / rule["path"]
            if rule["path"] in names and not (submodule / ".git").exists():
                raise ValueError(
                    f"{rule['unless_env']} requires an initialized {rule['path']} submodule"
                )
            if (submodule / ".git").exists():
                names.extend(
                    rule["path"] + "/" + name
                    for name in git_names(submodule, "ls-files", "--cached", "-z", env=env)
                )
        return names

    @cached_property
    def candidates(self):
        """Existing tracked paths in the source roots before policy exclusions."""
        paths = (self.root / name for name in set(self.names))
        return sorted(path for path in paths
                      if path.suffix in self.policy["source_suffixes"] and path.is_file())

    @cached_property
    def _tracked(self):
        return [path for path in self.candidates if self.includes(path)]

    def tracked(self):
        return list(self._tracked)

    def source_changes(self, raw):
        """Read --raw -z --no-renames pairs, keeping deleted sources but excluding gitlinks."""
        fields = raw.removesuffix(b"\0").split(b"\0") if raw else []
        for header, path in zip(fields[::2], fields[1::2], strict=True):
            old, new, _, _, _ = header.removeprefix(b":").split()
            name = os.fsdecode(path)
            if Path(name).suffix not in self.policy["source_suffixes"]:
                continue
            if {old, new} - {b"000000", b"160000"}:
                yield name, new not in {b"000000", b"160000"}

    def changed(self, reference, *, exclusions=True):
        """Use the same rename policy as the patch."""
        raw = subprocess.check_output(["git", "-C", str(self.root), "diff", "--raw", "--no-renames",
                                       "-z", reference, "--", *self.pathspecs(exclusions=exclusions)])
        return dict(self.source_changes(raw))
