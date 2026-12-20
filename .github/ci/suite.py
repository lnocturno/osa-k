"""Check both the exit status and the machine-readable checkout test results."""

import json
from pathlib import Path
import subprocess
import sys

from jsonschema import Draft202012Validator

OUT = Path("/out")


def read(path, schema):
    result = json.loads(path.read_bytes())
    spec = Path("schemas") / f"{schema}.schema.json"
    Draft202012Validator(json.loads(spec.read_bytes())).validate(result)
    return result


def main():
    actual = f"py{sys.version_info.major}{sys.version_info.minor}"
    if sys.argv[1] != actual:
        sys.exit(f"Expected {sys.argv[1]}, got {actual}")
    probe = OUT / "probe.json"
    with probe.open("xb") as stream:
        status = subprocess.run(["./osa-k", "self-test", "--probe", "--format", "json"], stdout=stream)
    record = read(probe, "self-test-probe")
    if status.returncode or record["state"] != "ready" or record["errors"]:
        sys.exit(f"Checkout probe failed: {record['errors']}")
    path = OUT / "result.json"
    status = subprocess.run(["./osa-k", "self-test", "--result-file", path])
    data = read(path, "self-test")
    print(json.dumps(data, indent=2))
    (OUT / "summary.md").write_text(
        f"Python {sys.version.split()[0]} — **{data['state']}** in {data['seconds']:.1f}s\n\n"
        f"{data['tests']} tests, {data['failures']} failures, {data['errors']} errors, "
        f"{data['skipped']} skipped, {data['unexpected_successes']} unexpected successes.\n"
    )
    if (status.returncode or data["status"] or data["state"] != "passed" or not data["tests"]
            or any(data[key] for key in ("failures", "errors", "skipped", "unexpected_successes"))):
        sys.exit("Expected a complete, successful checkout suite")


if __name__ == "__main__":
    main()
