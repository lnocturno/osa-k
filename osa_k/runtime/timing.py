"""Small inclusive phase counters, measured in the owning process."""

from contextlib import contextmanager
import math
import resource
import time


def validate_timing(timing, *, driver=False):
    """Check measurement records before publishing them in a public response."""
    def seconds(value):
        return type(value) in (int, float) and 0 <= value < math.inf

    def valid(row, name):
        if not isinstance(row, dict) or not seconds(row.get("wall_seconds")):
            return False
        if driver and name == "rules":
            return (isinstance(row.get("rule"), str) and isinstance(row.get("group_seconds"), list)
                    and all(map(seconds, row["group_seconds"])))
        if driver and name == "batches":
            return (isinstance(row.get("profile"), str) and type(row.get("batch")) is int
                    and row["batch"] >= 1)
        return (seconds(row.get("cpu_seconds")) and seconds(row.get("slot_seconds", 0))
                and type(row.get("tasks", 0)) is int and row.get("tasks", 0) >= 0
                and type(row.get("jobs", 1)) is int and row.get("jobs", 1) >= 1)

    if not isinstance(timing, dict):
        raise ValueError("Invalid timing record")
    for name, value in timing.items():
        rows = value if driver and name in ("rules", "batches") else [value]
        if not isinstance(rows, list) or not all(valid(row, name) for row in rows):
            raise ValueError(f"Invalid timing for {name}")


def cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.process_time() + usage.ru_utime + usage.ru_stime


@contextmanager
def measure(timing, name):
    """Include CPU of reaped children. Do not time concurrent threads individually."""
    start, used = time.monotonic(), cpu()
    try:
        yield
    finally:
        phase = timing.setdefault(name, {"wall_seconds": 0.0, "cpu_seconds": 0.0})
        phase["wall_seconds"] = round(phase["wall_seconds"] + time.monotonic() - start, 6)
        phase["cpu_seconds"] = round(phase["cpu_seconds"] + max(0, cpu() - used), 6)
