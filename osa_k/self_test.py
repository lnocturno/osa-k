"""Run checkout tests and publish a terminal result independent of console output."""

import json
import os
import signal
from pathlib import Path
import sys
import tempfile
import time
import unittest

from osa_k import SCHEMA_VERSION


class Terminated(KeyboardInterrupt):
    """Unittest propagates KeyboardInterrupt but turns other exceptions into test errors."""


def terminate(*_):
    raise Terminated


class Runner(unittest.TextTestRunner):
    result = None

    def _makeResult(self):
        self.result = super()._makeResult()
        return self.result


def anchor_tool_path():
    """Keep the caller's tool selection when discovery and fixtures change directories."""
    if not os.environ.get("PATH"):
        return
    entries = [str(Path(entry).absolute()) for entry in os.get_exec_path()]
    if any(os.pathsep in entry for entry in entries):
        raise ValueError(f"Cannot resolve relative PATH entries from {Path.cwd()}: "
                         f"the directory contains {os.pathsep!r}. Use an absolute PATH.")
    os.environ["PATH"] = os.pathsep.join(entries)


def enter_checkout(checkout):
    anchor_tool_path()
    os.chdir(checkout)


def run_tests(checkout, destination):
    started = time.monotonic()
    runner = Runner()
    loader = unittest.TestLoader()
    problems = []
    interrupted = 0
    try:
        enter_checkout(checkout)
        suite = loader.discover("tests", top_level_dir=".")
        runner.run(suite)
    except KeyboardInterrupt as error:
        interrupted = 143 if isinstance(error, Terminated) else 130
        problems.append(dict(kind="interrupted", test=None, reason="Interrupted"))
    except (Exception, SystemExit) as error:
        problems.append(dict(kind="runner", test=None, reason=repr(error)))
        print(error, file=sys.stderr)
    result = runner.result or unittest.TestResult()
    if not result.testsRun:
        problems.append(dict(kind="empty", test=None, reason="No tests ran"))
    incomplete = bool(problems or loader.errors or result.skipped)
    counts = {}
    for key, items in (("failures", result.failures), ("errors", result.errors),
                       ("skipped", result.skipped), ("expected_failures", result.expectedFailures),
                       ("unexpected_successes", [(test, "Unexpected success") for test in result.unexpectedSuccesses])):
        counts[key] = len(items)
        problems.extend(dict(kind=key, test=test.id(), reason=reason) for test, reason in items)
    if interrupted:
        state, status = "interrupted", interrupted
    elif incomplete:
        state, status = "incomplete", 2
    elif result.wasSuccessful():
        state, status = "passed", 0
    else:
        state, status = "failed", 1
    record = dict(schema_version=SCHEMA_VERSION, state=state, status=status, tests=result.testsRun,
                  **counts, problems=problems, seconds=time.monotonic() - started)
    if destination:
        # Link a fully written file, never replacing an earlier result or a concurrent writer.
        with tempfile.NamedTemporaryFile(dir=destination.parent, mode="w") as stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.link(stream.name, destination)
    if status:
        print(f"Self-test: {state} (exit {status})", file=sys.stderr)
    return status


def main(parser, argv, checkout):
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--probe", action="store_true", help="inspect checkout test dependencies")
    actions.add_argument("--result-file", type=Path, help="publish JSON to a new file")
    parser.add_argument("--format", choices=("text", "json"), help="output format for --probe")
    args = parser.parse_args(argv)
    if args.format and not args.probe:
        parser.error("--format requires --probe")
    destination = args.result_file.absolute() if args.result_file else None
    if destination and (os.path.lexists(destination) or not destination.parent.is_dir()):
        raise ValueError(f"Expected a new result file in an existing directory: {destination}")
    if not (checkout / "osa-k").is_file() or not (checkout / "tests/__init__.py").is_file():
        raise ValueError("Run self-test from the osa-k checkout")
    if args.probe:
        try:
            enter_checkout(checkout)
        except (ValueError, OSError) as error:
            errors = [str(error)]
            record = dict(schema_version=SCHEMA_VERSION, state="incomplete", resources={}, errors=errors)
        else:
            from tests.requirements import probe
            record = probe()
            errors = record["errors"]
        print(json.dumps(record, indent=2) if args.format == "json"
              else "\n".join(errors) or "Self-test dependencies available")
        return 2 if errors else 0
    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        return run_tests(checkout, destination)
    finally:
        signal.signal(signal.SIGTERM, previous)
