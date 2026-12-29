# Project CLI for automation

Call the executable in a pinned OSA-K checkout. The online commands use the same
[project selection](PROJECT_INTEGRATION.md#select-the-configuration) as
`run`. Keep the same checkout, configuration and build environment throughout
a job. Use a trusted project for any command that loads ProjectOps.

```text
osa-k project validate [--root DIR] [--config-dir DIR] [--project NAME]
                       [--check-ops] [--format text|json]
osa-k project plan [--root DIR] [--config-dir DIR] [--project NAME]
                   [--analyzer TOOL]... [--scope TARGET] [--profile NAME] [--rule FILE]
                   [--compile-commands FILE [--compile-manifest FILE]] [--format text|json]
osa-k project probe [--root DIR] [--config-dir DIR] [--project NAME]
                    [--analyzer TOOL]... [--scope TARGET] [--profile NAME] [--rule FILE]
                    [--compile-commands FILE [--compile-manifest FILE]] [--format text|json]
osa-k project verify-commands --project NAME [--scope TARGET] [--expect-build NAME=VALUE]...
                              --compile-commands FILE
                              --compile-manifest FILE [--format text|json]
osa-k project compile-commands [--root DIR] [--config-dir DIR] [--project NAME]
                              [--scope TARGET] --output FILE [--build-log FILE]
                              [--jobs N] [--format text|json]
```

For `plan`, `probe` and `run`, include a manifest with a supplied database
whenever the project declares multiple targets, even if you select just
one. A full compilation scan with [required build sources](PROJECT_OPS.md#required-build-sources)
also needs the manifest for a single target. `verify-commands` always checks a pair.

Text is the default. With `--format json`, capture stdout and stderr separately.
On exit 0 stdout contains one JSON object. Worker console output and
diagnostic messages go to stderr. On invalid input, build failure, worker error or
incomplete evidence the command exits 2 without a success object. SIGINT
and SIGTERM return 130 and 143 respectively. Always check the exit code
before parsing stdout. Never accept a previous file as evidence of success.

A completed environment probe also returns structured diagnostics on exit 2.
Check `schema_version` against version 1 for validation, plans, probes and
both compilation commands. Require the documented fields. The same version
identifies the [machine-readable results](REPORTS.md#machine-readable-results).
The separate `config_version` describes the project manifest and its operations.

## Discover configured analyzers

These examples use the [compiled library](../examples/README.md#compilation-database).
Run them from the temporary project checkout. For another project, substitute
its name, profile and enabled tools.

```sh
osa-k project validate --project example-library --format json
```

[Validation JSON schema](../schemas/project-validation.schema.json)

| Field | Meaning |
| --- | --- |
| `project`, `config_version` | Validated project name and project configuration version. |
| `analyzers` | Enabled analyzers in execution order. Each has a validated policy and references. |
| `ops.implements` | Registered operation names. Empty without a registration. |
| `ops.checked` | True when `--check-ops` checked every entry executable in a nonempty registration. |
| `ops.deferred` | Operation names whose entry executable depends on the build environment. Empty without `--check-ops`. |
| `targets` | All declared build targets mapped to `kernel` or `userspace`, even without an exporter. Empty if none are declared. |
| `build_variables` | Declared environment variable names for compilation provenance. Validation never reads their values. |
| `compile_scopes` | Accepted export scopes, starting with `all` and followed by declared target names. Empty if the project cannot export. These are build targets, separate from source selection scopes. |
| `capabilities` | Object keyed by exactly the enabled analyzer names. Values describe driver support, independent of installed tools. |

Validation checks configuration and model files. `--check-ops` adds
executable availability checks for [registered commands](PROJECT_OPS.md#register-build-commands).
It does not run the commands, probe native tools or build the project.

Use these fields of each capability to plan a run.

| Field | How to use it |
| --- | --- |
| `family` | `source` reads project files. `compilation` needs compiler actions. `kbuild` calls the module checker even when a database is supplied. |
| `selectors` | Supported requests. `full` uses the default selection, `file` accepts a positional path, `stdin` accepts a patch via `-`, `base` and `commits` accept revisions via the corresponding options, `scope` uses `--scope`, `profile` uses `--profile`, and `rule` uses `--rule FILE`. |
| `coverage_units` | Possible units of non-null `run.json` coverage. The actual unit depends on the selected input. |
| `requirements` | Native `binary` and its `override` variable, required `executables`, `python` symbols, `resources`, ProjectOps `operations` and `operations_with_database`. |

OSA-K uses `build_context` when registered and a build operation is needed.
A selector denotes a supported request. See the [analyzer guide](ANALYZERS.md)
for combinations and file limits. The recorded `selection.mode` describes
the resolved input selection. See `compilation.origin` for the database source.

## Plan a build

```sh
osa-k project plan --format json
osa-k project plan --analyzer cppcheck --profile core --format json
```

The [plan](../schemas/project-plan.schema.json) uses the same policy and
profile selection as a managed run. Each check includes a short
`description` for display alongside its name, selection, family,
coverage units, operations and requested target map. `consumers` names
the checks needing a fresh export. `export_scope` is null, one target or
`all`. A supplied database removes the export requirement. Use a common
selection for all named analyzers. Omit selectors for a full scan.
Each check declares `max_jobs`, the maximum useful parallelism within
the analyzer (one for Checkpatch, null for no fixed limit). The caller
allocates a budget with `--jobs` and schedules independent checks.
Planning resolves registrations, models and eligible inputs without
building or launching analyzers. Use a probe to inspect available tools
or validate supplied compiler inputs. A plan cannot prove coverage.

## Probe selected analyzers

```sh
osa-k project probe --analyzer csa --format json
osa-k project probe --analyzer csa --analyzer cppcheck --format json
```

Select one or more configured tools, or omit `--analyzer` for the full set.
[Probe JSON](../schemas/project-probe.schema.json) contains the project and
an `analyzers` map. Each entry lists resolved `executables` (null when missing),
`resources`, selected `operations`, blocking `errors` and `deferred` checks.
Exit 0 means no known blocker. An unsuccessful completed probe returns 2
with JSON. Argument errors may leave stdout empty. Check top-level `errors`
first. Discovery and configuration failures can leave `project` null and
`analyzers` empty. Each error has a `kind`, `state`, `name` and human-readable
`message`. Treat the first two fields as machine values.

| Kind | Example | State |
| --- | --- | --- |
| `analyzer` | Selected binary absent, invalid override, unsuccessful version command or unsupported analyzer version | `missing` or `broken` |
| `tool_dependency` | Required helper such as Perl, compiler or Python module | `missing` or `broken` |
| `project_dependency` | Missing declared header, unavailable project executable or broken ProjectOps command | `missing` or `broken` |
| `configuration` | Invalid manifest, selection or operation declaration | `invalid` |
| `resource` | Unusable rule set, database or checker data | `invalid` |

A caller may permit an optional check to be absent only after inspecting
**all** errors. For example, an absent analyzer with a broken explicit
override requires fixing the override. OSA-K never makes the skip decision.
Use `deferred` to distinguish checks that still need build inputs. A
`header/NAME` entry identifies a [declared dependency](PROJECT_INTEGRATION.md#declare-project-dependencies).
Repeat the probe with the exported database and manifest to check it for
the selected commands. An `executable/NAME` entry means the selected operation
uses `build_context` and the worker's final `PATH` is unknown until execution.
An `operation/NAME` entry means the same applies to the operation's entry
executable. The real operation must still succeed at runtime.
Independent checks still run when the analyzer is unavailable. For example,
a supplied compilation database can also reveal a missing compiler.
Coccinelle checks `pidfd_open` even if `spatch` is missing. An unrecognized
or unsupported Cppcheck version reports `analyzer/broken` even when
compilation database acquisition is deferred.

Each successful analyzer entry has `observed_sha256`. This hashes the
resolved policy, selection, exclusions, observed tool and helper files,
version output, available driver inputs, resources and recorded environment.
With a supplied database Cppcheck resolves the selected batches' required
headers, dependency include sites and external advisory headers using the
same search and temporary overlays as an analysis. The digest includes
observed header paths and content. Optional advisory headers never become
mandatory dependencies. An unsuccessful entry has null. Compare like selections in the same
environment. The digest can include absolute paths. It cannot certify
unobserved headers, dynamic libraries, future build outputs or host state.
It is insufficient on its own to authorize reuse. Validate the saved run
and match project and kit revisions, build inputs and any deferred checks.

The `CSA_CLANG`, `CLANG_TIDY` and `spatch` overrides can name a program
on `PATH` or a path to an executable. Relative paths, including relative
`PATH` entries, start at the invocation directory. OSA-K resolves these
overrides before starting the driver. If the selected executable is unavailable,
`run` reports `incomplete` with a null `tool.binary`. An explicit path never
falls back to a program of the same name on `PATH`. A compiler in the compilation database
is a separate tool dependency resolved from the command's `directory`,
even when its name matches the analyzer. Use the same environment
and working directory for probe and run. The resolved binary is recorded
in `run.json` under `tool.binary`.

For a bare command name, OSA-K checks each `PATH` entry in order. An empty
entry selects the launch directory. A non-executable candidate does not
block a later executable. If no candidate works, the probe reports
`broken` for an existing unusable file or a dangling symlink and
`missing` for an absent command. An unavailable explicit analyzer
override always reports `broken`.

OSA-K checks required binaries, Python support and installed resources,
including Smatch data and Coccinelle rules, version and builtins.
Checkpatch uses the bundled executable. Coccinelle can require
`cpp` for iterator models and GNU `sort` for versioned rules. Optional
metadata probes and dictionaries do not block selection. Only selected
operations require available command executables.

Coccinelle resolves relative rule and macro paths from the project root.
The probe checks each rule's options followed by the common `LINUXINCLUDE` and
`SPflags` options. `resources.builtins` lists the distinct absolute paths.
When the project provides `build_context`, the Smatch data check is deferred
until the run can use the project's `SMATCH_DATA_DIR`.

The probe never calls a build operation or performs analysis. Supplied
databases go through the driver's target and command selection, including
compiler lookup for Cppcheck. For a full scan with a supplied manifest,
the probe checks that the selected inputs cover the required sources in
each target. Multiple profiles may contribute to the same target.
Generated compiler inputs, context returned
by the project and the native kernel checker trial must wait for execution.
A successful probe cannot guarantee a successful analysis.

## Export a database

Keep the export and its manifest together. This example also probes the
consumers using the generated files.

```sh
set -e
job=$(mktemp -d)
osa-k project compile-commands --project example-library \
    --scope all --jobs 8 --output "$job/compile_commands.json" \
    --build-log "$job/build.log" --format json > "$job/export.json"
osa-k project probe --analyzer csa --analyzer cppcheck \
    --compile-commands "$job/compile_commands.json" --compile-manifest "$job/export.json" --format json
```

[Export JSON schema](../schemas/compile-commands.schema.json)

| Field | Meaning |
| --- | --- |
| `project`, `scope` | Checked project name and requested target. The default `all` requests the combined build. |
| `state` | Always `complete` on success. |
| `database` | Absolute path of the published compilation database. |
| `build_log` | Absolute path of the current compilation log. Always present, including when OSA-K selects the path. |
| `sha256` | Lowercase hex SHA-256 of the validated database bytes, including whitespace. |
| `binding_sha256` | Integrity check over project, scope, targets, ordered labels, database digest, ordered sources and producer provenance. |
| `sources` | Repository-relative paths in command order, including duplicates. |
| `producer` | Project and kit revisions and clean flags, `project.json` digest, build variables, metadata and required sources by target. |
| `total_commands` | Positive number of compiler actions, including repeated compilations. |
| `unique_sources` | Number of distinct resolved source paths across all actions. |
| `targets` | The full configured target map, including targets outside the requested scope. |
| `command_targets` | One target name per database entry in database order. |
| `kernel_commands`, `userspace_commands` | Integer counts of actions by kind. Their sum equals `total_commands`. |

The JSON response is the compilation manifest. Identify a command within
this export by the database `sha256` and its zero-based index. To find its
kind, look up `targets[command_targets[i]]`. A repeated path can have
different targets and flags. Compare the actual commands when comparing
different exports. Indices can change across builds.

[ProjectOps](PROJECT_OPS.md#compile_commands)
requires the project to assign a target to every action. Preserve the full
export response with the database.

The command prepares the same environment as a managed build. It inherits
the caller's build settings, applies the [job limit](ANALYZERS.md#limit-parallel-jobs),
calls the optional `build_context` once and requests one `compile_commands`
export. OSA-K schedules no clean, separate build, analyzer or Kbuild checker.
The project owns incremental build behavior and verifies native build success
and completeness for that scope. To reuse an earlier build, keep its outputs
and pass the same build settings. A project may still need to update targets.

OSA-K requires fresh action and log files. It checks every command,
directory and source and produces both the database and manifest.
Only the project can establish build completeness from its independent
inventory. Export after changes to build flags or generated inputs.

### Retain the build log

Use distinct, job-owned files outside project-managed build outputs.
Relative paths for `--output` and `--build-log` start in the caller's working
directory, even with `--root`. OSA-K creates parent directories and rejects
directories, symlinks, special files and aliases of the same file.

Without `--build-log`, OSA-K keeps the log in a fresh directory under
`.osa-k/compilation/` and prints its path on stderr. Use the JSON
field for automation. With `--build-log FILE`, OSA-K removes the previous
log after validating the request and preparing both destinations, before
calling `build_context`. It copies the current ProjectOps log byte for byte,
including compiler warnings, when the operation finishes. An incremental
build only reports work performed during this invocation.

| Outcome | Requested log | Database |
| --- | --- | --- |
| Successful export | Full log | Validated database, atomically replaced |
| Build or validation failure after writing diagnostics | Available log, possibly partial | Previous database intact |
| ProjectOps fails before writing a log | Absent | Previous database intact |
| Log publication fails | Export fails, check stderr | Previous database intact |

Use a fresh directory for each attempt, including retries. A rejected
request can leave existing files untouched. Do not share destinations
between concurrent exports. A log alone never proves success. OSA-K
stages the database beside its destination and publishes the log before
atomically replacing the database. If the response is interrupted after
publication, require a new successful invocation.

## Share one export across jobs

1. Validate the project. Resolve the requested checks with `project plan`.
   Skip export when `consumers` is empty.
2. Finish any prerequisite build. Export `all` once with `--build-log`.
   On failure, retain stderr and any log at the requested path and stop
   database consumers. On success, check the schema, project, scope, state
   and both paths. Retain the log and JSON with the pinned project and kit
   revisions and build inputs.
3. Keep both files immutable for consumers. Check the digest before reuse.
   Preserve absolute source, build, generated header and toolchain paths,
   including inside containers. Regenerate after any input or settings change.
4. Launch a separate `osa-k run TOOL --root "$root" --project "$name"
   --compile-commands "$job/compile_commands.json" --compile-manifest "$job/export.json"
   --run-dir "$job/$tool"`
   per consumer with the same configuration.
   They can run concurrently. Budget jobs per process. Collect each exit
   status and [managed result](REPORTS.md#verify-an-independent-run).

`--compile-manifest` requires `--compile-commands`. Projects with multiple
targets must supply both for external databases, even for a single target
selection. A single target also needs both for a full scan when
`build_context` declares `required_source_targets`. Otherwise, projects with
zero or one target may use a bare database subject to
[profile inventory checks](PROJECT_INTEGRATION.md#supply-compiler-context).
Consumers check the manifest against the configured project, target map,
requested scope, producer project revision when known, registration digest,
ordered sources, action counts and exact database bytes. The original
`database` and `build_log` paths record where the producer wrote these files.
Consumers read the supplied database and manifest only. A byte-for-byte copy
of the database is valid even if the build log stays on the producer. Only use manifests from a trusted producer. The digest cannot
authenticate target assignments or prove build completeness.

Independent database consumers request neither an export nor a build context
when that file is supplied. They apply their own policy and validate selected
commands. They cannot establish the supplied file's freshness on their own.
Use a target-specific export only for checks restricted to that target.
See the [working example](../examples/README.md#compilation-database).

## Verify a transferred export

Run in the directory containing the transferred pair. Use the project name
from the producer.

```sh
osa-k project verify-commands --project example-library --scope all \
    --compile-commands compile_commands.json --compile-manifest export.json --format json
```

Use the exact original scope, defaulting to `all`. Pass `--expect-build NAME=VALUE`
for each required effective producer variable. Use the same expectations
for `report verify`. Missing, unset and empty values are distinct. Only
an explicitly empty string matches `NAME=`. Check the original manifest
before scheduling consumers. Exit 0 returns the verified
export. Exit 2 rejects a missing, mismatched or invalid pair. Verification
checks action structure, byte and binding digests, labels and counts without
accessing original build paths. It relies on the producer for resolved path
identity, completeness, revision and freshness. A checksum cannot prove
authenticity. Retain the trusted producer's manifest and job provenance.
