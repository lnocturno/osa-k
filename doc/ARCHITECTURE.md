# OSA-K architecture

Start with the [command guide](../README.md) to run a check. This guide
describes where to change behavior and how the parts fit together.

## Follow one check

```text
osa-k run
  cli.run_command
    arguments.parse_run               parse arguments and reject invalid combinations
    resolve_project                   find the Git root and read project.json
    runner.run_checks                 coordinate the selected tools
      RunPlan.prepare                 validate each check and select inputs
      runner.prepare_build            request build context when needed
      export.shared_export            share one export across consumers
      runner.execute                  use a fresh report directory for this check
        resolution.describe_resolved  capture configuration and model hashes
        worker.write_driver           record the selected inputs and job limit
        osa-k _driver --request FILE  start an isolated process
          worker.dispatch             verify the request and reload the project
            execute_driver            verify the policy and create AnalysisContext
              ANALYZERS[name].execute call the native driver
        ReportSession.receive         check the worker result and exit code
        ReportSession.finish          publish run.json and the summary
        report_inventory              list retained files and sizes
      Invocation.publish              publish the terminal invocation index last
```

The [checkout script](../osa-k) and [module entry point](../osa_k/__main__.py)
call the same [CLI](../osa_k/cli.py). The `setup` command links the checkout
script into `~/.local/bin`.
The [Fedora installer](../osa_k/installer.py) uses only the standard library
and can run as a separate script. The CLI loads it on demand.
All analyzers enter through `osa-k run` and load the configured project.
Every run owns one [invocation](../osa_k/reporting/invocation.py). It reserves
a new directory and binds the plan to each member. The offline reader checks
the index, then loads each verified snapshot using only relative paths.
The coordinator runs the same check before publishing a clean or findings
verdict. [Compilation evidence](../osa_k/compilation/evidence.py) reuses the
command selector on saved paths and effective exclusions. The
[archive reader](../osa_k/reporting/archive.py) checks every entry while
staging only the files needed by this reader.
The [selection](../osa_k/execution/selection.py) describes what was requested.
The separate compilation request records how the driver obtains its inputs.
The [environment probe](../osa_k/execution/probe.py) reads the same analyzer
specification and check plan without running a build.

## Project boundary

A [named project](PROJECT_INTEGRATION.md) registers data and optional build
operations. [Discovery](../osa_k/project.py) selects the Git root.
The [manifest reader](../osa_k/integration/manifest.py) identifies the enabled
tools, source layout and supported operations.

- [Project](../osa_k/project.py) holds project paths, the manifest,
  shared source rules and the ProjectOps client. It contains no analyzer settings.
- [ResolvedPolicy](../osa_k/policy/resolution.py) binds one analyzer to its
  merged rules, validated settings and referenced models. The
  [registry](../osa_k/registry.py) connects each analyzer to the code that
  parses and describes its settings.
- [AnalysisContext](../osa_k/execution/context.py) adds the selected compilation
  inputs, job limit, source scope, process helpers and report callbacks for a
  single driver invocation.

The [ProjectOps client](../osa_k/integration/ops.py) dispatches a
[registered command](../osa_k/integration/commands.py) in a child process.
The project defines the operations, build inventory and shared lock paths.
OSA-K validates results and owns the database and manifest. See the
[operation definitions](PROJECT_OPS.md) for arguments and failure behavior.

[ProjectPaths](../osa_k/integration/manifest.py) resolves the configuration
directory once at discovery. The coordinator passes the project name, Git
root and absolute configuration directory to both the driver and per-file
checker. Project operations run at the Git root. A tool needs only its resolved inputs.

## Decide which inputs are eligible

[Project](../osa_k/project.py) reads the shared scope and the selected
tool configuration. [PolicySpec.read](../osa_k/analyzers/spec.py) applies
defaults, validates the merged rules and resolves model references.
All configuration files come from the same directory.

[The schema helpers](../osa_k/policy/schema.py) enforce common JSON types
and path rules. Each driver declares its optional field defaults alongside
its policy. Runtime resolution and the editor schema generator use those
same defaults. Validation rejects explicit nulls and unknown fields. Each
driver owns its additional semantic checks.
[ResolvedPolicy](../osa_k/policy/resolution.py) holds the result
for one analyzer. The driver caches it within the invocation so
source selection never has to parse a policy for each compilation command.
The worker checks the coordinator's configuration fingerprint at startup.
Each Kbuild checker request carries that same verified digest. The driver
checks model contents again after the build to catch changes during the pass.

[Scope](../osa_k/integration/scope.py) captures directory exclusions and submodule opt-ins
once per instance. Git pathspecs and diagnostic classification use that
snapshot. Cppcheck checks the native locations against the declared
dependency directories before classifying a finding. Tracked paths are cached for the
lifetime of the instance. Translate module-relative names at the Kbuild boundary.
Preserve the difference
between eligible files, configured compilation commands and completed checks.
See [coverage limits](COVERAGE.md) for what each driver can establish.

## Share compiler commands

[RunPlan](../osa_k/execution/plan.py) resolves a policy and model hashes for each check
before calling ProjectOps. Invalid checks retain an incomplete report. A
[compilation request](../osa_k/compilation/request.py) associates each active
profile with its target. The request names one supplied pair or a pending export. Clang tools have one input
for `all` or a named target. Cppcheck [selects profiles](../osa_k/analyzers/cppcheck/inputs.py)
using the target path, eligible sources and shared headers. The coordinator
uses these requests to decide whether to prepare a build and which tools
will share a [ProjectOps export](../osa_k/compilation/export.py).

The [standalone export](PROJECT_CLI.md#export-a-database) skips analyzer
planning. It uses the same build environment, ProjectOps validation and
evidence collection as the coordinator. Only validated bytes reach the
requested destination. The public response binds producer identity to the ordered inputs.

[The database reader](../osa_k/compilation/database.py) normalizes each
[compiler action](../osa_k/compilation/command.py) and preserves its argument
vector and position, including repeated compilations of the same file.
ProjectOps validates every exported action. The [manifest reader](../osa_k/compilation/manifest.py)
binds target labels to this order and checks the database digest and scope
on reuse. Workers receive the path to the manifest alongside the database.
Target identity comes from the build. Clang determines external kernel
diagnostic paths separately for each action. The [common selector](../osa_k/compilation/selection.py)
applies source scope and checks the selected actions from supplied databases.
[Clang](../osa_k/analyzers/clang_common/compilation.py) and [Cppcheck](../osa_k/analyzers/cppcheck/adaptation.py)
then adapt commands for their own native tools.

Compilation drivers collect declarations after selecting commands and
before starting native analysis. They combine tracked files from the
resolved scope, including opted-in submodules, with the selected inputs
even when Git ignores them. A repeated compilation contributes one
declaration per source marker. Cppcheck also includes retained forced
headers and the active profile model. The effective policy records the
inventory used for the run.

Source drivers bind declarations to the snapshots they analyze. The
saved policy uses the same declarations as the findings ledger, with
revision identities for commit checks. Reading a Git patch does not
require opening the index of a referenced submodule. A full scan of an
opted-in submodule still requires its checkout.

Standalone policy inspection has no build export and can only report
the declarations visible in the checkout.

## Send work to a subprocess

The [internal worker protocol](../osa_k/execution/worker.py) passes a versioned
JSON file to `_driver` and `_check`. Both validate the request type, project
identity, absolute paths and job limit. Workers reload the configuration and
verify the fingerprint of the effective policy, model contents and ProjectOps
registration before invoking the analyzer.

- A driver request carries the selected arguments, compilation paths and
  the executable recorded by the coordinator. For version-gated tools the
  executable must be an absolute path.
  Its parent directory identifies this run. The driver writes public JSON beside `run.json` and
  native files in `artifacts/`.
- A Kbuild checker request identifies the records directory and whether this
  call is a capability probe. Kbuild appends native arguments to the supplied
  command. OSA-K passes them through without interpreting them as CLI options.

These files belong to one invocation. A project implements only the
[ProjectOps interface](PROJECT_OPS.md) and treats the checker command as opaque.

## Own the process and its output

- [The runner](../osa_k/execution/runner.py) coordinates independent checks and retains
  failures. A failed shared export blocks its consumers. Other checks continue.
  Cancellation stops the sequence. The [job limit](../osa_k/runtime/jobs.py)
  is shared by the build and every driver. The runner prepares child environments
  without changing the coordinator's environment. Only checks that need
  ProjectOps build work receive the returned build variables.
- [CheckPlan](../osa_k/execution/plan.py) supplies the worker and the run manifest
  with the same database paths. Workers receive a private selection and
  verify the configured profiles. Project variables remain unchanged.
- [Coccinelle dispatch](../osa_k/analyzers/coccicheck/workers.py) registers
  Linux process descriptors for its own children. Validate every invocation
  before scheduling groups from all rules under one job limit. Any completed
  group releases a slot. The progress timer only refreshes the display.
  Keep a separate parser and log for each rule and group. Collect logs and
  coverage in submission order. On failure, signal all running process
  groups before waiting. Use one grace period for the entire set, then
  stop surviving descendants and reap every worker.
- [Process helpers](../osa_k/runtime/process.py) forward Make jobserver descriptors
  and stop owned process groups. A ProjectOps implementation serializes its
  Kbuild access with other users of the same build state.
- [ReportSession](../osa_k/reporting/evidence.py) allocates a unique directory
  before starting the driver. [Report callbacks](../osa_k/reporting/reports.py)
  route logs to that directory. Independent writers never share a report path.
- [SourceInventory](../osa_k/reporting/sources.py) tracks paths alongside
  native coverage and hashes of tool inputs. Every driver adds observations to
  [Findings](../osa_k/reporting/findings.py) during classification. It retains
  the declarations behind suppression decisions and the individual compiler
  actions behind grouped diagnostics. The managed worker reconciles the count
  of active diagnostics with the assessed verdict before publishing both files.
  The [snapshot reader](../osa_k/reporting/snapshot.py) verifies evidence before
  publication, during [offline verification](../osa_k/reporting/verify.py) and
  for [audit and comparison](../osa_k/reporting/audit.py). It needs no project
  checkout or installed analyzer. [Replay](../osa_k/execution/replay.py) uses a
  fresh check plan, caller-selected project and native executable, and compares
  the new session with the original.
- Each driver assesses its findings, failures and completion counts before
  returning an [AnalysisResult](../osa_k/reporting/result.py). Formatting
  a summary must preserve that decision. See the [Cppcheck assessment](../osa_k/analyzers/cppcheck/assessment.py)
  and its [separate renderer](../osa_k/analyzers/cppcheck/report.py).
  The worker writes a private result and a human-readable summary. The
  coordinator checks the worker exit code and the result against each other.
  Missing output or a contradiction makes the check incomplete. On
  interruption the coordinator preserves partial files.
  It writes the [public record](REPORTS.md#machine-readable-results) and
  lists the retained files. Each driver owns its detailed diagnostic formats.

## Change or add an analyzer

1. Put native arguments, validation, diagnostics and coverage accounting in
   the driver's package. Keep project-specific paths and build choices in the
   project repository. Share mechanisms where the underlying contract is the same.
   The [Clang lifecycle](../osa_k/analyzers/clang_common/lifecycle.py) prepares
   inputs, runs workers, classifies returned diagnostics, checks completion
   and publishes evidence even on failure. CSA interprets plist results and
   clang-tidy interprets YAML. [Sparse and Smatch](../osa_k/analyzers/sparse_smatch/)
   share the Kbuild checker protocol. [Cppcheck](../osa_k/analyzers/cppcheck/) owns profile selection, compiler
   contexts, diagnostic classification and presentation.
2. Declare [`AnalyzerSpec` and `PolicySpec`](../osa_k/analyzers/spec.py)
   in the package's `spec.py`. See the [CSA example](../osa_k/analyzers/csa/spec.py).
   Load each policy and its source readers inside the `policy` factory.
   Kbuild invokes one process per input. Registration must stay independent
   of other analyzers' parsers, drivers and report writers.
   Register the spec in [ANALYZERS](../osa_k/registry.py). Its order determines
   `run all`. Supply the schema, validator, optional source exception inventory,
   settings and execution function. Set `family` to `source`, `compilation`
   (with `profiles`) or `kbuild` (with `checker`). Declare
   supported `selectors` and `coverage_units` for project discovery. The
   default is a full scan measured in translation units.
3. Add tests for a successful scan, empty selection, active findings, failure
   and incomplete execution. Put isolated logic in [unit tests](../tests/unit/)
   and CLI, subprocess and native tool cases in [integration tests](../tests/integration/).
   Use the [shared fixtures](../tests/fixtures/) to create temporary Git projects.
   Keep tests discoverable with `osa-k self-test`.
   Tests of a specific project's build, paths or model behavior belong to that project.
4. Update the [editor schemas](../CONTRIBUTING.md#change-a-configuration-format),
   [report contract](REPORTS.md) and [exception guide](EXCEPTIONS.md)
   when changing their formats. Run the [autonomous tests](../CONTRIBUTING.md#check-the-driver-checkout).
