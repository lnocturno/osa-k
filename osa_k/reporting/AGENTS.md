# Reporting and offline verification

Read [report contracts](../../doc/REPORTS.md), [coverage](../../doc/COVERAGE.md)
and [policy audit](../../doc/AUDIT.md) for the affected evidence.

- Follow a verdict from [AnalysisResult](result.py) to the
  [invocation index](invocation.py). Keep statuses, coverage, failures,
  findings and suppression decisions consistent across the CLI,
  [schemas](../../schemas/) and saved evidence.
- Check both [snapshot validation](snapshot.py) and
  [caller expectations](verify.py). Verify every member before accepting
  the invocation. Missing, inconsistent or partial evidence cannot
  establish a successful scan.
- Keep public records self-contained. Offline readers must work after
  moving a report and removing the project checkout. Resolve evidence
  inside the invocation. Recorded absolute paths describe the original
  run. Keep worker requests and private logs out of the public interface.
- Update [archive handling](archive.py) when adding public evidence.
  Packing can preserve a failed run for diagnosis. Integrity checks
  cannot authenticate the writer. Never modify a saved run while reading it.
- Follow the [test guidance](../../tests/AGENTS.md). Cover a moved
  directory and a packed invocation, missing or altered evidence, and
  the distinction between findings and incomplete execution.
