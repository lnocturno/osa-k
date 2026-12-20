# Autonomous tests

Follow the [checkout test guide](../CONTRIBUTING.md#check-the-driver-checkout).
Keep tests discoverable by `unittest` and independent of consumer projects.

- Put isolated policy, parsing and accounting checks in [unit](unit/).
  Use [integration](integration/) for the public CLI, subprocesses,
  project operations, archives and real analyzers.
- Reuse [project fixtures](fixtures/project.py) for small configurations,
  [ManagedProject](fixtures/managed.py) for complete invocations and
  [DriverTest](fixtures/driver.py) for isolated driver behavior.
- Work in temporary directories. Initialize and stage inputs in a
  temporary Git repository when testing source discovery. Isolate
  `HOME`, tool paths and environment changes. Leave the kit checkout
  usable on a read-only mount.
- Use stubs for controlled failures and native tools for their actual
  behavior. Assert the selected inputs and completed work as well as
  diagnostics and exit status. A zero exit can also mean a skip.
- Declare new suite prerequisites in [requirements.py](requirements.py).
  Make unavailable tools visible through the probe and explicit skips.
  A skip makes the suite incomplete. Keep malformed output and failed
  execution distinguishable from a missing dependency.
