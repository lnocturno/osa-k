# Read and verify a run

Start at the directory printed by `osa-k run`. One invocation can contain
several analyzer reports. Pass the whole directory or its
[archive](#archive-an-invocation) to the offline commands.

| Question | Where to look |
| --- | --- |
| Did every check finish? | [Verify the invocation](#verify-an-independent-run) and check the recorded status. |
| What needs attention? | Open `reports/TOOL/summary.log` or [read the diagnostics](#inspect-saved-diagnostics). |
| Which inputs were checked? | Compare [coverage and source paths](COVERAGE.md). |
| Why was a finding suppressed? | [Audit exceptions and compare runs](AUDIT.md). |
| Why did an analyzer stop? | Read `failures` in `run.json` and the [retained evidence](#find-the-evidence). |

## Read the result

The console shows the project, tools and scope before running the native
checks. Each summary includes counts, active diagnostics, coverage and
any failures. Checkpatch and Cppcheck group counts by severity and rule. Coccinelle
groups by rule. The clang-tidy summary shows up to three examples per
check. Its native logs and YAML exports preserve the full diagnostics.
Use `V=1` for additional detail where supported. The console lists paths
to the saved reports. For automation, read the invocation index and the
[diagnostic records](#diagnostic-occurrences) directly.

Tool crashes, frontend errors and unfinished work fail a check even
when the native tool or `make` returned zero. Policy exceptions can make
individual diagnostics non-blocking. Check both the outcome and the
[measured work](COVERAGE.md#units-of-work).

A setup failure can leave an incomplete `run.json` without driver output.
A request that would create a missing active source root fails before
creating the report directory.

## Machine-readable results

Every invocation owns a new directory. Pass `--run-dir PATH` for a known
destination (the leaf must not exist). Otherwise OSA-K creates a unique
directory under `.osa-k/reports/` in the checked project. The console prints
the invocation path. Use a fresh explicit destination for each automated run.
Generated invocation directories inside the checkout have their own
`.gitignore`. Other changes remain visible to replay.

```text
result.json
compilation/                 shared export or supplied manifest when needed
reports/TOOL/
    run.json
    policy.json
    summary.log
    execution.log
    sources.json
    findings.json.zst
    artifacts/
```

Use [the completed run schema](../schemas/run.schema.json) to validate
`run.json`. Read `schema_version`, `analyzer`, `outcome` and `status` first.
Version 1 defines the following terminal outcomes.

| Outcome | Exit | Meaning |
| --- | --- | --- |
| `clean` | 0 | The selected analysis completed with no active findings. Policy exceptions can still apply. |
| `skipped` | 0 | The driver had no applicable work. |
| `findings` | 1 | The analysis completed with active findings. |
| `incomplete` | 2 | Setup, execution or coverage failed. Some findings may already be available. |
| `interrupted` | 130 or 143 | The active check was interrupted by SIGINT or SIGTERM. |

`findings` counts active diagnostics. `failures` lists reasons for an
incomplete or interrupted check. Each failure has `code` and `message`.
Cppcheck can also supply `profile`, `batch` (one-based), `input`,
`native_status` and `log` relative to the analyzer report directory.
A missing field means no evidence was available at that granularity.
`driver_status` preserves the driver code
when available. An individual native command can have a different exit code.
A driver can report several native invocations. Their detailed records
explain the classification. `files.json` lists files relative to the analyzer
report directory. `command` describes the worker invocation or the requested
check if preparation failed. Allow extra fields for provenance and settings.

While a check is active, `status` and `outcome` are null. A reader must
require a terminal result before accepting a check. A configuration or
argument error can stop the command before any directory exists.
`run all` continues independent checks and returns 2 if any check is
incomplete, otherwise 1 for findings or 0 for only clean or skipped checks.
Interruption stops the sequence and takes precedence over earlier results.

Use [`sources.json`](COVERAGE.md#source-inventory) to connect
`coverage` to paths, command indices and selected targets. An early
failure can leave `coverage` null and omit the diagnostic files.

The report records the project name in `project` and the absolute configuration
directory in `config_dir`. Inspect `project_info` for
Git branch, worktree state, ProjectOps file digest and build metadata.
For both the project and the kit, OSA-K requests untracked files even
when local Git preferences hide them. A clean worktree requires a successful
`git status` with empty stdout and stderr. A directory scan warning appears
in `worktree.stderr` and prevents confirmation of a clean checkout even
when Git exits with zero. Check
`configuration` for the project's selected environment variables. A source
check can have empty build metadata.

For an automatic compiler export, `compilation/export.json` in the invocation
records consumers, state and the normalized ProjectOps result alongside
`compile_commands.json` and `build.log`.

### Phase measurements

`result.json` records shared `timing` for planning, build context, compiler
export, analyzer metadata and report handling, and final verification when
performed. A Checkpatch replay measures its own planning phase, excluding
verification of the saved report. Each `run.json` records the phases its driver reached, including
`analysis` and evidence `publication`. Named phases contain cumulative
`wall_seconds` and `cpu_seconds`, including CPU time charged to the process
and its reaped children. Nested phases overlap. Do not add their durations.
Partial runs can have an empty object.

Where measured, `workers` includes the configured `jobs` limit, task count
`tasks` and total occupied `slot_seconds`. Divide the latter by positive
worker wall time to estimate average concurrent tasks. Waiting for I/O
counts as occupancy. The value does not measure CPU utilization.
Coccinelle measures rule and command preparation in `preparation` and
records `rules` in submission order. Each entry gives the `rule`, elapsed
`wall_seconds` from launching its first group to reaping its last worker,
and `group_seconds` in input group order. Rules can overlap. Use the
`workers` phase for elapsed time across all groups.
Cppcheck adds `batches` with
`profile`, `batch` and native `wall_seconds`. Native internal threads
are opaque to OSA-K. Timing never affects coverage or the verdict.

### Diagnostic occurrences

Every managed analyzer publishes [`findings.json.zst`](../schemas/findings.schema.json)
when the driver returns an assessment. Each entry retains its analyzer,
lower-case severity, rule, message, context and available position. `file` is
project-relative. Missing locations and untyped rules use null. Sparse and
Smatch also record `rule: null` for policy declarations in findings and
audits, including declarations with no matches. External
locations can carry `external_file`. Preserve the native logs for the complete
tool output, including frontend failures and messages outside the selected scope.

| Analyzer | What a finding represents |
| --- | --- |
| Checkpatch | One diagnostic, including duplicates, quoted patch context, any revision and source or layout matches. Disabled categories produce no observations. |
| Coccinelle | One selected semantic patch report. `severity` is `report`, `rule` is the rule stem, and column ranges use `column` and `end_column`. |
| CSA | One validated plist diagnostic for a compiler `action`, including active caller locations in `calls`. |
| clang-tidy | One group by location, checker and message. Every original compiler action, note and decision remains in `occurrences`. Any active occurrence makes the group active. |
| Cppcheck | One diagnostic for a profile, build target and batch. Headers and whole-program findings may have no unique command. Advisories remain visible as suppressed. `checkersReport` is tool metadata. |
| Sparse and Smatch | One selected warning or Smatch diagnostic with its Kbuild input, any function name and available notes. Checker probes and build messages stay separate. |

For Clang, `action.command_index` identifies the original zero-based row in
the database. `target` and `kind` distinguish compilation contexts for shared
sources. For clang-tidy use `native_counts` to measure occurrences before
grouping. A grouped verdict can contain both suppressed and active occurrences.

`matches` lists the identifiers of verified declarations in precedence order.
The first match supplies the suppression `reason`. Look up any identifier in
`declarations` from the same file. Source identifiers include the snapshot,
path and comment line. Layout identifiers use the policy array and index.
They are local to the report. `counts.total` equals `active + suppressed`,
`by_severity` includes both groups and `active` equals `run.json`'s `findings`.
Check the terminal outcome before using any partial evidence.

## Inspect saved diagnostics

Use `report findings` for a completed invocation. Select an analyzer when
the invocation contains more than one report. For example, a run containing
Cppcheck can be read from either the original directory or a packed copy.

```sh
osa-k report findings --run ./run --analyzer cppcheck --format json
osa-k report findings --run ./run.tar.zst --analyzer cppcheck --grouped
osa-k report findings --run ./run.tar.zst --analyzer cppcheck --grouped --format json
```

The first command returns the validated findings document. The Cppcheck
view groups identical files, positions, severities, rules, messages and
context within one run. Locations without a file or positive line number
stay separate. Each occurrence keeps its original zero-based index,
profile, target, batch and suppression decision. Header and whole-program
diagnostics have no inferred compiler command.

The grouped JSON has `schema_version: 1`. Its `counts` and `declarations`
come from the original evidence. `group_counts` counts unique groups,
with any active occurrence making the group active. Each entry in `groups`
has separate `active` and `suppressed` counts and an `occurrences` array.
Successful display returns 0 even for active findings. Use `report verify`
for the original verdict. Neither command modifies the report.

### Cppcheck call evidence

A [call context](COVERAGE.md#cppcheck-call-context) decision keeps the
native XML, native exit and diagnostic fingerprint. The occurrence links
to a `call_context` declaration with the definition, profile, build target
and `calls`. Each call identifies an export index, dependency file, caller
and source coordinates. The audit counts that decision as applied.

The primary batch retains `analysis.xml`, `context-INDEX.ci` and compiler
stderr. The source inventory records the batch directory, original root,
header aliases, compiler version, arguments, graph options and SHA-256
digests of inputs, preprocessing results, XML and graphs. Offline readers
verify the export, command selection and completion, then replay each
decision against the recorded XML and graph. This also works for a packed
run without the original compiler, checkout or build tree.

## Verify an independent run

Capture the process status and verify the whole invocation before using
any verdict. This example runs from a configured Git project with CSA
enabled. Set `name` to the project name from `project.json`.

```sh
name=example-library
job=$(mktemp -d)
status=0
osa-k run csa --project "$name" --require-coverage --audit \
    --run-dir "$job/run" || status=$?
verified=0
osa-k report verify --run "$job/run" --project "$name" --analyzer csa \
    --expect-status "$status" --require-full --require-coverage --examples 3 \
    --format json > "$job/verified.json" || verified=$?
case $verified in
    0|1) cat "$job/verified.json" ;;
    *) exit 2 ;;
esac
exit "$verified"
```

The [invocation index](../schemas/result.schema.json) contains `project`,
`requested`, the ordered `analyzers` plan, a fresh `invocation_id`, aggregate
`status` and ordered `reports`. Each report entry records the analyzer,
relative `directory`, outcome, status and SHA-256 of `run.json`. Each run
records the same invocation ID and the plan digest. OSA-K publishes the
terminal index atomically after the individual records. Cancellation can
leave a partial index that lists only finalized reports. An early failure
or abrupt process death can leave no index. Neither case qualifies as
successful verification.

Move the complete invocation as a unit. The reader rejects missing,
duplicate, unexpected, redirected or mismatched reports. It verifies
all members and any shared database at fixed relative paths. Recorded
absolute paths are provenance only. A supplied manifest is captured as
`compilation/export.json`. Keep the original pair for reproducing the build.
Offline verification reconstructs the expected selected and excluded
indices from the ordered project paths, targets and saved policy. Dropping
one command from a repeated source or an entire source fails the check.
Automatic exports include the database for byte verification. A Cppcheck
run with call context also retains a copy of a supplied database in
`reports/cppcheck/artifacts/context-database.json`. Treat its compiler
arguments and paths as private build data.

Use separate invocation paths for concurrent checks. Checks that read sources directly and
checks with an immutable supplied database can use a read-only checkout
with an external run directory and writable temporary storage. Git metadata,
headers and compiler paths must remain accessible. Project builds, locks
and Kbuild workspaces still need the access required by the project.
Do not mutate shared inputs while readers are active.

* `--require-coverage` on `run` makes a skipped or unmeasured check incomplete (exit 2).
  It applies to each requested analyzer. Omit it for a diff that may be empty.
* `--audit` adds an informational `audit.json` for each verified result,
  including findings. An audit failure emits a warning and preserves the
  analysis verdict. The [offline audit](AUDIT.md#audit-a-saved-run) also works later.

`report verify` reads `run.json`, `policy.json`, `sources.json` and
`findings.json.zst` without loading the checkout or running a tool.
It verifies the evidence hashes, resolved selection, analyzer coverage units,
terminal outcome, diagnostic counts and suppression references. Worker
selection is required. Exit 0 means clean or skipped, 1 means verified active
findings and 2 means invalid evidence, incomplete analysis or an unmet
expectation. On 0 or 1, `--format json` returns a [verified invocation](../schemas/report-verification.schema.json)
with `index`, compact `runs` keyed by analyzer and `compilation`. The latter is
`null` without a verified export. Otherwise it contains the export's
`scope`, `binding_sha256` and `producer`, including the producer's recorded
`variables` and `metadata`. Each summary retains the invocation ID, project,
analyzer, original `cwd` and `config_dir`, selection, outcome, status,
coverage and active `findings` count. `project_info` and `osa_k` provide
`commit` (null when unavailable) and `clean` (true only for a confirmed
clean tree). `project_info.metadata` contains project build metadata.
The full `run.json` includes the analyzer environment and tool probes.

Add `--examples 3` for up to three active diagnostic examples **per analyzer**
in `runs.<analyzer>.diagnostics.examples`. The default is zero. The first
active locations in evidence order retain project or external paths, position,
severity, rule, message and `active_occurrences`. Cppcheck groups by the
same location and context as `report findings --grouped`. Clang-tidy counts
only active occurrences within each group. `diagnostics.occurrences` counts
all recorded native hits (`total`, `active`, `suppressed`). The analyzer's
`findings` count continues to determine its verdict. Use `report findings`
to inspect all occurrences, context and suppression decisions.

`timing` contains aggregate phases. `slowest_operations` lists up to three
measured rules or batches in descending wall time with `kind`, `name`
and `wall_seconds`. The full timings remain in `run.json`. All members
and their shared export must pass verification before any summary is returned.

Use `--expect-build CC=gcc --expect-build MODE=debug` to check the build
offline. Only declared `build_variables` can satisfy these expectations.
An unset variable is distinct from an empty string. A matching export
does not establish the freshness of inputs outside the recorded context. A completed
verification returning 2 emits a [rejection](../schemas/report-verification-error.schema.json).

Its `state` distinguishes `invalid`, `incomplete`, `interrupted` and
`expectation_failed`. Only `incomplete` supplies the available failure
records with their `analyzer`. These records are diagnostic evidence.
Never reuse a rejected result. An argument error or abrupt exit may leave
stdout empty. Retain stderr and the original evidence for diagnosis.

Choose expectations from the original job request. For example, a
Checkpatch diff can be matched against the resolved base commit and a
full Clang scan against the exact compilation manifest used for the job.

| Expectation | Evidence checked |
| --- | --- |
| `--analyzer` | Exact original request. Use `all` for `run all` even with a single configured analyzer. |
| `--expect-status` | Recorded aggregate status equals the observed process exit. |
| `--expect-build NAME=VALUE` | Exact variable in the verified compilation producer. Repeat to require all values. |
| `--expect-database` | Every compiler consumer used this exact absolute supplied path. No access to that path is required. |
| `--mode`, `--base` | Exact selection mode and resolved comparison commit ID. A skipped Checkpatch diff requires an empty source selection. |
| `--require-coverage` | Completed work in a positive number of native units. |
| `--require-full` | A non-skipped scan without file, rule, revision, scope or profile restrictions. Compiler inputs require a verified export. Cppcheck must cover all configured profiles. Policy exclusions still apply. |
| `--require-profile NAME` | Complete, positive coverage of exactly the named Cppcheck profile requested with `--profile`, without a file selector. |
| `--require-scope NAME` | Complete, positive coverage of exactly the named CSA or clang-tidy target requested with `--scope`. |
| `--commit`, `--kit-commit` | Successful Git probes and exact full commit IDs. |
| `--require-clean-worktrees` | Clean project and kit at analysis time and for a bound compilation producer. |
| `--compile-manifest` | An export matching the project, target map, database bytes and ordered target labels. For compiler inventories, indices must also match their target labels. |

Choose at most one of `--require-full`, `--require-profile` and
`--require-scope`. All three require verified evidence for checks using a compilation database.
They accept the original combined export or the matching single-target
export according to which database supplied the run. The manifest must match the exact export used by the run. See the [mixed example](../examples/README.md#mixed-builds).

Keep checkouts and external configuration immutable during the job.
A Git revision cannot attest to submodule contents, local edits or build options.
A kit distributed without Git metadata cannot confirm a commit. Compare site-specific paths and
settings in the verified JSON if needed. Verification checks internal
consistency and cannot authenticate the archive or prove build completeness.

## Archive an invocation

Use the directory containing `result.json`. In this example `./run` is
a full scan with measured coverage. Choose a new `.tar.zst` file outside it.

```sh
osa-k report pack --run ./run --output ./run.tar.zst --format json
osa-k report verify --run ./run.tar.zst --require-full --require-coverage
```

The archiver retains every regular file and directory including native logs,
rejects symlinks and special files, and checks its SHA-256 inventory before
publishing. It accepts failed attempts for investigation. Packing alone
does not verify a verdict. The response includes `schema_version` 1,
`archive`, `files`, `original_bytes`, compressed `bytes` and `sha256`.

Pass an invocation directory or an OSA-K archive to `report verify`,
`report findings`, `policy audit` (including `--baseline`) or Checkpatch
replay. Readers check the whole archive and stage only public evidence
and shared compiler inputs in temporary storage. Keep the archive SHA-256
with the job record. Use trusted archives. The internal inventory detects
accidental damage. It cannot authenticate the writer. Compare the original
process exit code with the verified status. Retain the source directory
until verification and durable transfer have succeeded. Packing never
removes files. Avoid transferring both copies unless needed for inspection.

The index, runs, source inventories and findings share `schema_version: 1`.
Keep the producer and reader on the same checkout revision when retaining
reports for later use. A rejected or incomplete report cannot establish
a reusable result.

## Find the evidence

Read diagnostics through `report findings`. OSA-K hashes the stored
Zstandard bytes before decoding the JSON. Archive verification also covers
private files. The archive is the transfer unit for both good and failed runs.
Large native outputs may use a `.zst` suffix. The original invocation
command can reference a temporary uncompressed path. Use the retained
inventory when investigating a failure. The Clang ledger keeps command
outcomes and references native evidence. Validated per-command receipts
are transient. Cppcheck retains its original progress and adapted commands
compressed, and stores each compiler probe with its input and output.
Coccinelle keeps ordered `groups.json.zst` receipts per rule and the original
worker streams. Private filenames are for inspection only.

| Evidence | Contents |
| --- | --- |
| `run.json`, `summary.log` | Public result and human-readable summary. |
| `files.json` | Paths and byte sizes of retained files, excluding the inventory itself. |
| `execution.log` | Driver output, including progress and errors. |
| `request.json` | Private worker input, present when the request was prepared. |
| `policy.log`, `policy.json`, `exceptions.log` | Policy and exception snapshot when available. |
| `sources.json`, `findings.json.zst` | [Source inventory](COVERAGE.md#source-inventory) and [diagnostic occurrences](#diagnostic-occurrences). |
| `artifacts/` | Driver-specific files and native logs. |
| Sparse/Smatch logs and checker records | Separate build/checker output, selected findings, input arguments and completion status. |
| CSA `csa.json` and `inputs/` | Selected and unconfigured inputs, removed GCC flags, per-command status, original logs and native multi-file path reports. |
| Clang-tidy `clang-tidy.json` and `inputs/` | Selected inputs, adaptations, classifications, native logs, YAML diagnostics and per-input completion profiles. |
| Cppcheck logs and manifests | XML v2 diagnostics in each batch’s `analysis.xml`, rendered messages and notes, original progress, build context, selected inputs and checker coverage. |
| Coccinelle worker directory | Original logs, source input lists, parser hints, rule status and `findings.json`. |
| `checkpatch.out`, `checkpatch.effective.out` | Native output and the report marking approved findings as `EXEMPT`. |
