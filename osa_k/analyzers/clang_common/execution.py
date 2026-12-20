"""Run Clang commands in parallel and require a complete result for every input."""

import concurrent.futures
import json
import subprocess


def invoke(ctx, command, directory, log_path, cancelled):
    if cancelled.is_set():
        raise ValueError("Analysis cancelled before launch")
    with log_path.open("w") as stream:
        process = ctx.process.start(command, cwd=directory, stdout=stream, stderr=stream)
        try:
            # A short check should release its slot as soon as the process exits.
            while not cancelled.is_set():
                try:
                    return process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
            raise ValueError("Analysis interrupted")
        finally:
            if process.poll() is None:
                ctx.process.stop(process)


def run_workers(check, selected, jobs, cancelled, records):
    """Preserve completed records even if a worker fails or the caller cancels."""
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=jobs)
    try:
        futures = [
            pool.submit(check, index, entry, cancelled)
            for index, entry in enumerate(selected)
        ]
        for future in concurrent.futures.as_completed(futures):
            records.append(future.result())
    finally:
        cancelled.set()
        pool.shutdown(wait=True, cancel_futures=True)
    records.sort(key=lambda row: row["index"])
    return [
        f"{record['file']}: {error}" for record in records for error in record["failures"]
    ]


def verify_records(directory, expected, *, label):
    count = sum(1 for _ in directory.glob("*.json"))
    if count != len(expected):
        raise ValueError(f"Incomplete {label} inventory: {count}/{len(expected)} records")
    for index, entry in enumerate(expected):
        path = directory / f"{index:05d}.json"
        if not path.is_file():
            raise ValueError(f"Missing {label} input record: {path}")
        record = json.loads(path.read_text())
        if (
            record["index"] != index
            or record["file"] != entry["file"]
            or record["original"] != entry["original"]
            or record.get("command_index") != entry.get("command_index")
            or record.get("target") != entry.get("target")
            or record["state"] != "complete"
            or record["status"] != 0
        ):
            raise ValueError(f"Failed or unfinished {label} input: {path}")
