# Origin Static Analysis Kit (OSA-K)

OSA-K runs static analyzers on C projects and Linux kernel modules.
Define source selection and exceptions in the project, then run one tool
or the whole set. CSA, clang-tidy and Cppcheck can share a single export
of the actual compiler commands.

A quiet tool can still miss a file or stop partway through a build.
OSA-K checks which inputs finished and reports gaps alongside findings.
You can verify a saved result, audit exceptions and compare diagnostics
on another machine without rebuilding the project.

| Analyzer | Command | Required input |
| --- | --- | --- |
| [Checkpatch](doc/CHECKPATCH.md) | `osa-k run checkpatch` | Tracked sources, selected files or a patch |
| Coccinelle | `osa-k run coccicheck` | Sources and semantic patch rules |
| Clang Static Analyzer (CSA) | `osa-k run csa` | Compilation database |
| clang-tidy | `osa-k run clang-tidy` | Compilation database |
| Cppcheck | `osa-k run cppcheck` | Compilation database |
| Sparse | `osa-k run sparse` | [Kbuild operation and kernel tree](doc/ANALYZERS.md#kbuild-checks) |
| Smatch | `osa-k run smatch` | [Kbuild operation and kernel tree](doc/ANALYZERS.md#kbuild-checks), Smatch data |

## Quick start

Start in the OSA-K checkout on Linux with Git, a C compiler as `cc` and
Clang. The `python3` command must provide **Python 3.14 or newer** with
`compression.zstd`. This example creates a temporary Git project,
exports its build commands and checks one C file
with CSA. The last command verifies the result offline.

```sh
set -e
sample=$(mktemp -d)
cp -R examples/compiled/. "$sample/"
git -C "$sample" init -q
git -C "$sample" add .
./osa-k project validate --root "$sample" --check-ops
./osa-k project probe --root "$sample" --analyzer csa
./osa-k run csa --root "$sample" --require-coverage --run-dir "$sample/report"
./osa-k report verify --run "$sample/report" --project example-library \
    --analyzer csa --require-full --require-coverage
```

The verifier prints `example-library csa (full): clean`. Open
`$sample/report/reports/csa/summary.log` for the human-readable result.
The adjacent `run.json` includes these fields.

```json
{
  "outcome": "clean",
  "status": 0,
  "findings": 0,
  "coverage": {
    "unit": "translation_unit",
    "selected": 1,
    "completed": 1,
    "failed": 0,
    "excluded": 0
  }
}
```

Here the one selected compiler command finished. A second build of
the same file with different flags would count as another unit.

See the [examples](examples/README.md) for tracked source checks, mixed
builds and a kernel module.

The remaining examples assume [`osa-k` is on `PATH`](doc/INSTALLATION.md).
Use the full spelling of long options shown by `osa-k COMMAND --help`.

## Scope and limits

A clean result covers the selected inputs under the recorded policy.
It can include suppressed diagnostics. The project supplies the build
inventory, so a clean check of one build cannot establish coverage of
other targets. [Coverage](doc/COVERAGE.md) explains what each tool
can confirm and how repeated compiler commands count.

Run the tools on trusted inputs. The kit can invoke project commands and
compilers. See [trusted inputs and report contents](SECURITY.md) before
running an unfamiliar checkout or sharing a report.

## Run a project

[Connect your project](doc/PROJECT_INTEGRATION.md), then inspect the
selection and run the enabled analyzers from the project's Git checkout.

```sh
osa-k project validate
osa-k policy files
osa-k run all --jobs 8
```

OSA-K reads `scripts/analyzers/project.json` and the adjacent
`<tool>/config.json` files. Use `--root` to select the project from another
directory. Use `--config-dir` to select an absolute or project-relative
configuration directory. These options work for `run`, `policy` and the
project commands that read the checkout.

```sh
osa-k project validate --root /work/library --config-dir scripts/osa-k --check-ops
osa-k run all --root /work/library --config-dir scripts/osa-k
```

Builds use [registered commands](doc/PROJECT_OPS.md#register-build-commands).
`project validate --check-ops` checks resolvable entry executables. Use
`project plan --format json` to see which operations a selection will need.
Probes may run compilers from the database.

`run all` runs the configured tools in sequence, sharing one compiler export
when multiple tools need it. Independent checks continue after a failure.
See [analyzer options](doc/ANALYZERS.md) for individual inputs, parallelism
and build requirements.

For independent jobs, use the [project CLI](doc/PROJECT_CLI.md) to plan
the selection, probe its requirements and share one verified export.
The [compiled example](examples/README.md#compilation-database) shows
how to pass a database and its manifest to separate analyzers.

## Read results

Open `reports/TOOL/summary.log` inside the printed invocation directory.
Check each tool's [run record](doc/REPORTS.md#machine-readable-results)
before using the process exit code in automation.

| Exit | Outcome | Meaning |
| --- | --- | --- |
| 0 | `clean` | The selected work finished with no active findings. |
| 0 | `skipped` | No applicable work ran. Use `--require-coverage` to reject this case. |
| 1 | `findings` | The check completed with active diagnostics. |
| 2 | `incomplete` | Setup, execution or coverage failed. Invalid requests can also exit 2 before creating a report. |
| 130 or 143 | `interrupted` | SIGINT or SIGTERM stopped the run. The report can be partial. |

For `run all`, an incomplete check takes precedence over findings.
Interruption stops the sequence. For a full CI scan, require positive
coverage and [verify the invocation](doc/REPORTS.md#verify-an-independent-run)
against the observed exit code.

```sh
job=$(mktemp -d)
status=0
osa-k run all --require-coverage --audit --run-dir "$job/run" || status=$?
osa-k report verify --run "$job/run" --analyzer all --expect-status "$status" \
    --require-full --require-coverage --examples 3 --format json > "$job/verified.json"
```

Keep the entire invocation even on failure. [Pack it](doc/REPORTS.md#archive-an-invocation)
for transfer. The verifier, [findings reader](doc/REPORTS.md#inspect-saved-diagnostics)
and [policy audit](doc/AUDIT.md#audit-a-saved-run) accept the archive directly.
See the [mixed build example](examples/README.md#mixed-builds) for checking one
profile and grouping repeated Cppcheck diagnostics.

## Documentation

| Task | Guide |
| --- | --- |
| Try a working project | [Source, compilation database and Kbuild examples](examples/README.md) |
| Connect a repository | [Project configuration](doc/PROJECT_INTEGRATION.md), [ProjectOps](doc/PROJECT_OPS.md) |
| Share a reproducer | [Trusted inputs and report contents](SECURITY.md) |
| Automate independent checks | [Project CLI and JSON contracts](doc/PROJECT_CLI.md) |
| Install and run analyzers | [Requirements](doc/INSTALLATION.md), [recommended sources](doc/INSTALLATION.md#recommended-sources), [driver options](doc/ANALYZERS.md) |
| Control build cost | [Parallel jobs](doc/ANALYZERS.md#limit-parallel-jobs), [compiler command reuse](doc/ANALYZERS.md#share-compiler-commands) |
| Review quality and scope | [Reports](doc/REPORTS.md), [coverage](doc/COVERAGE.md), [exceptions](doc/EXCEPTIONS.md), [audit and comparison](doc/AUDIT.md) |
| Develop OSA-K | [Contributing and tests](CONTRIBUTING.md), [architecture and extension points](doc/ARCHITECTURE.md), [agent instructions](AGENTS.md) |

## License

OSA-K is licensed under the [GNU General Public License, version 2 only](LICENSE)
(`GPL-2.0-only`).
