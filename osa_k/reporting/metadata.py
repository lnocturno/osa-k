"""Collect and display checkout identity, tool versions and effective inputs."""

import hashlib
import os
import re
import subprocess
import tempfile
from pathlib import Path

from osa_k import __version__
from osa_k.analyzers import checkpatch
from osa_k.registry import ANALYZERS
from osa_k.runtime.process import anchor_tool_paths, executable_path
from osa_k.reporting.policy import policy_exception_lines, policy_exception_sections
from osa_k.reporting.reports import report_section

CHECKOUT = Path(__file__).resolve().parents[2]


def probe(command, env=None, *, cwd=None, stderr=subprocess.STDOUT):
    try:
        result = subprocess.run(command, env=env, cwd=cwd, stdout=subprocess.PIPE, stderr=stderr,
                                text=True, errors="replace", timeout=15)
        record = {"command": command, "status": result.returncode, "output": result.stdout.strip()}
        if result.stderr:
            record["stderr"] = result.stderr
        return record
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"command": command, "status": None, "output": str(error)}


def git_probe(root, *args):
    """Keep trace output and other Git diagnostics out of machine-readable fields."""
    return probe(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL)


def worktree_status(root):
    """Keep warnings from incomplete Git directory scans separate from tracing."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_TRACE")}
    # Unset Trace2 targets fall back to the system and global Git configuration.
    env.update(GIT_TRACE2="0", GIT_TRACE2_EVENT="0", GIT_TRACE2_PERF="0")
    return probe(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=normal"],
                 env, stderr=subprocess.PIPE)


def clean_worktree(record):
    # Git can exit successfully after skipping an unreadable directory.
    return (isinstance(record, dict) and type(record.get("status")) is int
            and record["status"] == 0 and record.get("output") == "" and record.get("stderr", "") == "")


def tool_assets(tool, path):
    if tool == "checkpatch":
        assets = [path.with_name(name) for name in checkpatch.SCRIPT_DATA]
        assets.append(path.parent.parent / checkpatch.DOCUMENTATION)
        return {asset.name: hashlib.sha256(asset.read_bytes()).hexdigest()
                for asset in assets if asset.is_file()}
    return {}


def tool_info(tool, env=os.environ):
    executable = ANALYZERS[tool].executable(env)
    if tool == "checkpatch":
        path = Path(executable)
        perl = executable_path("perl", env)
        command = [perl or "perl", str(path), "--version"]
        if not perl:
            version = {"command": command, "status": None, "output": "Executable unavailable: perl"}
        else:
            try:
                child = dict(env)
                anchor_tool_paths(child)
                with tempfile.TemporaryDirectory(prefix="osa-k-version-") as scratch:
                    version = probe(command, child, cwd=scratch)
            except (OSError, ValueError) as error:
                # Only a scan with selected inputs requires a usable child environment.
                version = {"command": command, "status": None, "output": str(error)}
    else:
        binary = executable_path(executable, env)
        if not binary:
            version = {"command": [executable, "--version"], "status": None,
                       "output": f"Executable unavailable: {executable!r}"}
            return {"binary": None, "version": version}
        path = Path(binary)
        version = probe([binary, "--version"], env)
    result = {"binary": str(path), "version": version}
    if path.is_file():
        result["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    source = path.parents[2] / "SOURCE" if tool == "checkpatch" else path.with_name(f"{tool}-source.txt")
    if source.is_file():
        result["source"] = source.read_text()
    if tool == "checkpatch":
        result["data_sha256"] = tool_assets(tool, path)
    if "source" not in result and path.is_file() and (rpm := executable_path("rpm", env)):
        package = probe([rpm, "-qf", str(path.resolve())], env)
        if package["status"] == 0:
            result["source"] = "Package: " + package["output"]
    return result


def configuration(project, tool, environment):
    variables = list(project.spec.build_variables)
    spec = ANALYZERS[tool]
    if spec.override:
        variables.append(spec.override)
    variables.append("BUILD_JOBS")
    return {name: environment.get(name, "unset") for name in variables}


def identity_lines(project, data):
    info = data["project_info"]
    return [f"Project: {project.spec.name}", f"  Commit: {data['commit']['output']}",
            *(f"  {k}: {v}" for k, v in sorted(info["metadata"].items()))]


def metadata(root, project, tool, command, environment, build=None):
    """Keep provenance even when the subsequent policy resolution fails."""
    checkout = (CHECKOUT / ".git").exists()
    return {"analyzer": tool, "commit": git_probe(root, "rev-parse", "HEAD"),
            "project": project.spec.name, "config_dir": str(project.paths.config_dir),
            "config_in_project": project.paths.config_dir.is_relative_to(root),
            "project_info": {
                "metadata": build or {}, "ops_sha256": project.ops.digest,
                "required_sources": project.ops.required_sources,
                "branch": git_probe(root, "branch", "--show-current"),
                "worktree": worktree_status(root),
            },
            "osa_k": {"version": __version__, "worktree": (
                worktree_status(CHECKOUT) if checkout else None
            ), **(
                git_probe(CHECKOUT, "rev-parse", "HEAD")
                if checkout else {"status": None, "output": ""}
            )},
            "command": command, "cwd": str(Path.cwd()), "tool": tool_info(tool, environment),
            "environment_tools": {name: probe([name, "--version"], environment)
                                  for name in ("make", "gcc", "ld", "pahole",
                                               *ANALYZERS[tool].extra_probes)}}


def version_text(tool, name):
    probe_result = tool["version"]
    if probe_result["status"] != 0:
        return f"unavailable (version probe exit {probe_result['status']})"
    output = probe_result["output"]
    if name == "checkpatch":
        # --version prints the help page, whose first line is Usage, not the version.
        match = re.search(r"^Version:[ \t]*(\S[^\r\n]*)", output, re.MULTILINE)
        return match[1] if match else "unavailable (no Version field in help output)"
    lines = output.splitlines()
    if name == "clang-tidy":
        return next((line.strip() for line in lines if "LLVM version" in line),
                    "unavailable (no LLVM version in tool output)")
    return lines[0] if lines else "unavailable (empty version output)"


def print_environment(project, data):
    tool = data["tool"]
    print("\n".join(identity_lines(project, data)))
    revision = data["osa_k"]
    print("OSA-K version:", revision["version"])
    if revision["status"] == 0:
        print("OSA-K commit:", revision["output"])
    print(f"\nTool: {tool['binary']}")
    print(f"Version: {version_text(tool, data['analyzer'])}")
    if tool.get("source"):
        print(tool["source"].strip())
    if tool.get("sha256"):
        print(f"SHA256: {tool['sha256']}")
    settings = data["configuration"]
    print("\nConfiguration:")
    for key, value in settings.items():
        print(f"  {key}={value}")
    if data["analyzer"] != "checkpatch":
        print("\nEnvironment:")
        for name, version in data["environment_tools"].items():
            text = version["output"].splitlines()
            print(f"  {name}: {text[0] if text else 'unavailable'}")


def print_selection(data):
    selected = data["selection"]
    if selected["mode"] == "diff":
        print(f"\nAnalysis mode: source diff against {selected['base']} "
              "(working tree; commit messages excluded)")
    elif selected["mode"] == "rule":
        print("Analysis mode: single Coccinelle rule", selected["rule"])
    elif selected["mode"] in {"files", "commits", "stdin"}:
        print("\nAnalysis mode:", selected["mode"])
    else:
        print("\nAnalysis mode: full configured scope")
    if "scope" in selected:
        print("Compilation target:", selected["scope"])
    if "profile" in selected:
        print("Profile:", selected["profile"])
    if "compilation" in data:
        print("Compilation database:", data["compilation"]["origin"])


def model_lines(data, policy):
    details = policy_exception_lines(policy, compact=True)
    if data["analyzer"] != "cppcheck":
        for model in policy["tool_setup"].get("models", []):
            details.append(f"Model: {model['path']}: {model['reason']}")
        field = ANALYZERS[data["analyzer"]].includes
        for header in policy["tool_setup"].get(field, []):
            path = header["path"]
            label = "Clang" if field == "clang_includes" else "Checker"
            details.append(f"{label} include: {path}: {header['reason']}")
            if "targets" in header:
                details.append(f"  Active targets: {', '.join(header['active_targets']) or 'none'}")
            if header.get("builtin_headers"):
                details.append("  Use Clang builtin headers")
            if "source_dirs" in header:
                details.append(f"  Source directories: {', '.join(header['source_dirs'])}")
                active = header["active_source_dirs"]
                details.append(f"  Active directories: {', '.join(active) or 'none'}")
            if path in policy["native_files_sha256"]:
                details.append(f"  SHA256: {policy['native_files_sha256'][path]}")
        for limitation in policy["tool_setup"].get("limitations", []):
            details.append("Model limitation: " + limitation)
    return details


def print_metadata(project, data, policy):
    print_environment(project, data)
    print_selection(data)
    configured = policy["configured_policy"]
    print(f"\nScope: {configured['coverage']}")
    print("Policy:", policy["policy_file"])
    rules = sum(len(rules) for _, rules in policy_exception_sections(configured))
    inline = "see the saved policy" if ANALYZERS[data["analyzer"]].policy().inventory else "unavailable"
    print(f"Exceptions: {rules} configured diagnostic rules; "
          f"inline declarations: {inline} (not matched diagnostics)")
    details = model_lines(data, policy)
    print(report_section("Configured policy and models", details), flush=True)
