"""Configure clang-tidy and run one native check per command."""

import json
import time
from pathlib import Path

from osa_k.analyzers.clang_common import execution
from osa_k.analyzers.clang_common.findings import capture, unique_findings
from osa_k.analyzers.clang_common.lifecycle import run
from osa_k.analyzers.clang_common.policy import classify_anchors, classify_headers
from osa_k.runtime.files import write_record
from osa_k.runtime.process import executable_path

from .commands import arguments
from .diagnostics import classify, declare_exceptions, findings, source_bytes
from .exceptions import inventory
from .report import summary


def configuration(policy):
    return {
        "Checks": "-*,clang-diagnostic-*," + ",".join(policy["checks"]),
        "CheckOptions": {row["name"]: row["value"] for row in policy["check_options"]},
        "HeaderFilterRegex": ".*",
        "SystemHeaders": True,
        "UseColor": False,
        "WarningsAsErrors": "",
        "InheritParentConfig": False,
        "FormatStyle": "none",
    }


def check(ctx, index, entry, directory, tool, config, cancelled):
    prefix = directory / f"{index:05d}"
    record_path, log_path, exported = (
        prefix.with_suffix(suffix) for suffix in (".json", ".log", ".yaml")
    )
    profile_dir = prefix.with_suffix(".profile")
    command = [
        tool,
        "--config-file=" + str(config),
        "--export-fixes=" + str(exported),
        "--enable-check-profile",
        "--store-check-profile=" + str(profile_dir),
        entry["file"],
        "--",
        *arguments(entry),
    ]
    record = dict(
        entry,
        index=index,
        state="started",
        status=None,
        command=command,
        log=str(log_path),
        export=str(exported),
        findings=[],
        failures=[],
    )
    write_record(record_path, record)
    began = time.monotonic()
    try:
        record["status"] = execution.invoke(ctx, command, entry["directory"], log_path, cancelled)
        if record["status"]:
            raise ValueError(f"clang-tidy exited with status {record['status']}")
        profiles = list(profile_dir.glob("*.json"))
        if len(profiles) != 1:
            raise ValueError("Missing or ambiguous native check profile")
        profile = json.loads(profiles[0].read_text())
        if Path(profile["file"]).resolve() != Path(entry["file"]) or not profile["profile"]:
            raise ValueError("Native check profile does not confirm the selected input")
        record["findings"] = findings(exported, log_path.read_text(errors="replace"), entry)
        record["state"] = "complete"
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        record["state"] = "failed"
        record["failures"] = [str(error)]
    finally:
        record["seconds"] = round(time.monotonic() - began, 3)
        write_record(record_path, record)
    return record


def load_yaml():
    try:
        import yaml
    except ImportError as error:
        raise ValueError(f"Install python3-pyyaml with LibYAML support: {error}") from error

    if not hasattr(yaml, "CSafeLoader"):
        raise ValueError("Install python3-pyyaml with LibYAML support")
    return yaml


def native_options(ctx, directory, tool, config, yaml):
    defaults = directory / "native-defaults.yaml"
    with defaults.open("w") as stream:
        status = ctx.process.run(
            [tool, "--config-file=" + str(config), "--dump-config"],
            stdout=stream,
            stderr=stream,
        ).returncode
    if status:
        raise ValueError("Cannot obtain native clang-tidy options")
    try:
        native = yaml.load(defaults.read_bytes(), Loader=yaml.CSafeLoader)
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid native clang-tidy configuration: {error}") from error
    if not isinstance(native, dict) or not isinstance(native.get("CheckOptions"), dict):
        raise ValueError("Missing native clang-tidy check options")
    return native["CheckOptions"]


def prepare(ctx, directory, result):
    source_bytes.cache_clear()
    yaml = load_yaml()
    result["yaml_version"] = yaml.__version__
    tool = executable_path(ctx.executable)
    if not tool:
        raise ValueError(
            "clang-tidy is unavailable; install clang-tools-extra or set CLANG_TIDY"
        )
    policy = ctx.rules
    config = directory / "config.json"
    settings = configuration(policy)
    write_record(config, settings)
    native = native_options(ctx, directory, tool, config, yaml)
    for name, value in ctx.settings["api_options"].items():
        if name in settings["CheckOptions"]:
            raise ValueError(f"Policy must not replace project API integration: {name}")
        original = native.get(name, "")
        separator = "," if name.endswith("StringCompareLikeFunctions") else ";"
        settings["CheckOptions"][name] = (
            str(original) + separator + value if original else value
        )
    write_record(config, settings)
    for options, name in (
        (["--verify-config"], "verify.log"),
        (["--list-checks"], "checkers.log"),
        (["--dump-config"], "effective-config.yaml"),
    ):
        with (directory / name).open("w") as stream:
            status = ctx.process.run(
                [tool, "--config-file=" + str(config), *options], stdout=stream, stderr=stream
            ).returncode
        if status:
            raise ValueError(f"Invalid or unavailable clang-tidy configuration; see {name}")
    enabled = set((directory / "checkers.log").read_text().split())
    if not policy["checks"] or any(check not in enabled for check in policy["checks"]):
        raise ValueError("Requested clang-tidy check is unavailable; see checkers.log")
    result["checks"] = policy["checks"]

    def worker(index, entry, stop):
        return check(ctx, index, entry, directory / "inputs", tool, config, stop)

    return worker, inventory


def finish(ctx, result, records):
    declare_exceptions(ctx, records)
    classify(records, ctx.rules, ctx.root)
    classify_anchors(ctx, records, read=lambda path: source_bytes(str(path)))
    classify_headers(ctx, records)
    capture(ctx, records, grouped=True)
    rows = unique_findings(row for record in records for row in record["findings"])
    return sum(row["disposition"] == "active" for row in rows.values())


def execute(ctx, arguments):
    return run(ctx, arguments, label="clang-tidy", prepare=prepare, finish=finish, summary=summary)
