# Contributing to OSA-K

Start with the [architecture guide](doc/ARCHITECTURE.md) for the path from
a command to a report. A new project using existing tools only needs its
[project configuration](doc/PROJECT_INTEGRATION.md) and any required build
operations. Keep its build commands, repository paths and native models there.

## Check a change

Use Python 3.14 or newer with `compression.zstd` and run the checks from
the OSA-K checkout.

```sh
uvx --from ruff==0.17.7 ruff check .
./osa-k self-test
```

[Ruff](ruff.toml) checks the entire checkout, including the executable
and the examples. Rule `C901` limits each function to a McCabe complexity
of 10. Separate parsing, validation and reporting when they have distinct
inputs and failure modes.

A skip makes the suite incomplete. Inspect the reported reason. Use the
[compiled example](examples/README.md#compilation-database)
to exercise the three compilation database consumers together.

For a type check of the runtime, point `ty` at a Python 3.14 environment
with PyYAML installed so it can resolve the clang-tidy reader.

```sh
uvx --from ty==1.5.0 ty check --python "$(command -v python3)" osa_k
```

For a new analyzer, implement the [driver and policy hooks](osa_k/analyzers/spec.py)
and follow the [extension checklist](doc/ARCHITECTURE.md#change-or-add-an-analyzer).
Keep native outcome classification independent of console rendering. Exercise
clean, skipped, findings and incomplete results through the CLI. Keep actual
product checkouts out of the autonomous test suite.

## Check the driver checkout

Run `./osa-k self-test` in the OSA-K checkout or `osa-k self-test` from
any directory after setup. The suite uses Python unittest discovery, temporary
Git repositories and [sample project operations](tests/fixtures/sample_ops.py).
Install Git, Make, a C compiler, PyYAML with LibYAML support and jsonschema
(`python3-pyyaml` and `python3-jsonschema` on Fedora). Tests that require
an unavailable native tool report skips and the suite exits incomplete.
The suite creates its own projects. Tests of a particular product build or policy belong in that
product's repository.

```sh
python3 -m unittest discover -s tests/unit -t .
python3 -m unittest discover -s tests/integration -t .
./osa-k self-test
```

For automation, run the [checkout probe](schemas/self-test-probe.schema.json)
before the suite. A ready environment returns 0. Missing programs, fixture
files or Python dependencies produce `incomplete` and exit 2. The probe and
native Cppcheck tests require [Cppcheck 2.22 or newer](doc/ANALYZERS.md#cppcheck).
An unsupported version leaves those tests skipped and the suite incomplete.
The probe, the suite and direct integration test discovery resolve relative
`PATH` entries from the invocation directory before changing directories.
If that directory contains `:`, use only absolute `PATH` entries. Otherwise
the runner stops before selecting any tools. The probe needs only the kit
checkout. It cannot guarantee that a tool will work.

```sh
./osa-k self-test --probe --format json
out=$(mktemp -d)
./osa-k self-test --result-file "$out/result.json"
```

The second command keeps the console output. It atomically publishes a
[new result file](schemas/self-test.schema.json) in an existing directory
relative to the caller or at an absolute path. Existing paths are rejected.
Check both the process status and the record. A missing file never confirms
success. Version 1 records `tests`, `failures`, `errors`, `skipped`,
`expected_failures`, `unexpected_successes`, `seconds` and `problems`
with test IDs and reasons when available.

| State | Exit | Meaning |
| --- | --- | --- |
| `passed` | 0 | At least one test ran, with no skips or unexpected outcomes. |
| `failed` | 1 | Test failures, errors or unexpected successes. |
| `incomplete` | 2 | Discovery or runner failure, no tests or at least one skip. Inspect every count before applying a local skip policy. |
| `interrupted` | 130 or 143 | The runner caught an interrupt or termination signal. |

The [Makefile](Makefile) provides `make lint` and `make test`.
Use `make test RESULT_FILE=path` to collect the same JSON evidence as CI.
Run them from the checkout with Ruff and the test dependencies on
`PATH`. They can run independently. For automated checks, keep the
probe output, test result and console log even when a command fails.
Use the result file for counts and individual failures.

## Continuous integration

[CI](.github/workflows/ci.yml) runs on pull requests, pushes to `main`
and manual dispatch. The quality job checks whitespace, Ruff, ty,
actionlint and ShellCheck. The [native jobs](.github/workflows/native.yml)
use Fedora 45 containers. After the build they run without network access,
with the checkout mounted read-only and a separate output directory.

- Both Python 3.14 and 3.15 must pass the complete suite without skips.
- The [examples](examples/README.md) exercise all seven analyzers. The
  Kbuild job compiles an external module with Sparse and Smatch. The other
  examples cover clean results, an active diagnostic and incomplete analysis.
- A minimal Python 3.14 container on ARM64 reads reports produced on x86-64.
  It receives only the kit, the verification script and the saved results.
  It checks coverage, findings, a baseline comparison and rejection of a
  truncated archive.

Open the job summary for counts and download the job artifact for logs,
test records or example archives. Artifacts expire after seven days.
The [upstream check](.github/workflows/upstream.yml) runs separately every
Monday or on demand. It tests the source and Kbuild examples with current
Checkpatch, Coccinelle, Sparse and Smatch and records the revisions.
The job applies the [Checkpatch series](doc/CHECKPATCH.md)
to Linux master before running the examples. Regular CI verifies the
committed bundle offline.

For `upstream` only, start in a clean, disposable OSA-K clone. Set
`LINUX_TREE` to an external Linux checkout and `revision` to the Linux
commit recorded by the job. Before building the image, commit the trial
import locally so the Kbuild archive can verify both clean worktrees.

```sh
python3 vendor/checkpatch/update.py --linux "$LINUX_TREE" "$revision"
git -c user.name=CI -c user.email=ci@example.org commit --allow-empty \
    -m "Test Linux $revision" -- vendor/checkpatch
test -z "$(git status --porcelain)"
```

Discard the clone after the run. Keep the trial commit out of the
maintained snapshot.

To reproduce a native job on Linux with Docker Buildx, run as a regular
user. Choose `py314`, `py315`, `examples`, `kbuild` or `upstream`.

```sh
check=py314
target=$check
if [ "$check" = examples ]; then target=py315; fi
out=$(mktemp -d)
docker buildx build --load --target "$target" --no-cache-filter upstream \
    -f .github/ci/Containerfile -t osa-k-check:local .
docker run --rm --init --network none --user "$(id -u):$(id -g)" \
    -v "$PWD:/src:ro" -v "$out:/out" osa-k-check:local .github/ci/run.sh "$check"
```

## Change a configuration format

The project manifest version covers ProjectOps registration. Machine
results share `SCHEMA_VERSION` in [the package](osa_k/__init__.py).
Keep producers, offline readers, schemas, examples and tests in sync.
Document required fields, outcomes and operation results together with
the commands that expose them. Worker requests are private to a single
OSA-K checkout.

The [schema generator](schemas/generate.py) reads registered policy fields
and includes the on-disk fields extracted before validation. Regenerate
the per-tool files after changing a policy. Maintain the
[project](schemas/project.schema.json), [project CLI](doc/PROJECT_CLI.md),
[compiler actions](schemas/compilation-actions.schema.json), [plan](schemas/project-plan.schema.json), [invocation](schemas/result.schema.json),
[run](schemas/run.schema.json), [source inventory](schemas/sources.schema.json),
[findings](schemas/findings.schema.json) and [audit](schemas/audit.schema.json)
schemas separately.

```sh
python3 -B -m schemas.generate
python3 -B -m unittest tests.unit.project.test_schemas tests.unit.reporting.test_result
```
