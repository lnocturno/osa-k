# Running the analyzers

[Install the tools](INSTALLATION.md) for your selection.
Run `osa-k run TOOL` from the checked project or pass `--root PATH`.
For a full Cppcheck or Coccinelle scan, omit the file argument.
Both commands reject a lone `all` file argument. Use `osa-k run all`
to run all configured analyzers.
Each tool uses its own [configuration](PROJECT_INTEGRATION.md#enable-tools).
Use `osa-k run --help` for the shared CLI and [examples](../examples/README.md)
to try the three ways a project can supply its inputs.

## Source checks

Both drivers read tracked sources without requesting a build context.
Explicit script and rule directories take precedence. Otherwise OSA-K
searches the caller's `KERNEL_BUILD/scripts` if set, then the module build
and source trees and `/usr/src/kernels/<release>`. Set `TARGET_KERNEL_RELEASE`
to search for a release other than the running kernel.

### Checkpatch

Set `strict` and `max_line_length` explicitly. The optional
`version_comparisons` list declares the project's
[version comparison exceptions](EXCEPTIONS.md). Omitting the list
grants no exceptions.

Install Git, Perl and the Linux Checkpatch scripts. Set `CHECKPATCH_PATH`
to the directory containing `checkpatch.pl` if needed.
`osa-k locate checkpatch` prints
the selected executable or exits 3 if unavailable.

```sh
osa-k run checkpatch
osa-k run checkpatch src/example.c
osa-k run checkpatch --base HEAD
osa-k run checkpatch --commits main
git diff | osa-k run checkpatch -
```

A plain run scans tracked files. Explicit files are relative to the project root. The base mode checks the combined working tree
diff. Commit mode checks each commit after the base. Standard input uses
only the supplied patch context. Pass `-` as the only input in that mode.
Each patch or selected file must produce
one native summary. In file mode the completion names must match the
input list, including repeated paths. Use a fresh [invocation directory](REPORTS.md#verify-an-independent-run)
for each patch.

To prepare a standalone snapshot, choose a new output directory. The
default revision is Linux `master`. A full 40-digit commit SHA skips the
remote reference lookup.

```sh
snapshot="$(mktemp -d)/checkpatch"
osa-k fetch checkpatch --output "$snapshot"
export CHECKPATCH_PATH="$snapshot/scripts"
osa-k locate checkpatch
```

OSA-K asks the GitHub API for the commit at `refs/heads/master`. If the
request fails or times out, it tries `git ls-remote`. Each lookup has an
eight-second limit. An ambiguous response stops the fetch.

One curl process downloads `checkpatch.pl`, `spelling.txt`,
`const_structs.checkpatch`, `type_macros.checkpatch` and `checkpatch.rst`
in parallel at the resolved commit. Pinned revisions must also contain all
five files. Lookup, transfers and retries share a 45-second network budget.
The command logs lookup and snapshot times to stderr. It publishes the
directory only after every transfer succeeds and every file is nonempty.
Existing destinations are refused.

Keep `scripts/checkpatch-source.txt` for the resolved revision and SHA-256
digests. The digests describe the downloaded files. Compare them with a
trusted earlier receipt when reproducing a run.

CI can run this command in a preparation job and supply the snapshot to
an image build or mount it read-only at runtime. Set `CHECKPATCH_PATH` to
the mounted `scripts` directory inside the job. The consumer controls image
contents, pinning and update cadence. Analyzer runs never invoke `fetch`.

### Coccinelle

Choose `skip_non_report_rules` explicitly. A rule that declares virtual
modes without report mode is recorded as skipped when this is true.
Otherwise it fails preparation. Each project also decides how to handle
standalone macro definition errors and records its reason.

Install `spatch` with Python support. Workers use Linux process descriptors
to wait for any completed job. Both `project probe --analyzer coccicheck`
and `self-test --probe` check that the host allows `pidfd_open`.

Set `COCCINELLE_DIR` to a directory of
rules or use the kernel rule tree. Use `--rule FILE` to select one rule. A positional path restricts
source selection independently. Relative paths start at the project root.

```sh
osa-k run coccicheck src/example.c
osa-k run coccicheck --rule rules/self_compare.cocci
```

Register either or both optional `macros` and `iterators` models. Omit
unused models. To derive parser hints from project sources, add
`source_macros` to `coccicheck/config.json`.

```json
{
  "source_macros": [
    {"file": "include/log.h", "name": "LOG_EVENT", "reason": "Expose the complete logging expression."}
  ]
}
```

Each name needs one definition in the specified file, across all conditional
branches. OSA-K appends the definition, including continuations, to the private
builtins file. It replaces comments with spaces, preserving quoted literals
and token boundaries. Variadic iterators use the same comment handling
while keeping their parameter names and GNU comma operators. The raw
definition remains available for matching parser errors. OSA-K records
the source digest and schedules definition files
before consumers. Check parser behavior with and without the selected hint.

For the known digest of Linux `add_namespace.cocci`, the worker copy keeps
the report script and drops the transformation-only declarer that interferes
with `#undef MODULE_IMPORT_NS`. Review the original and adapted rule hashes
and the recorded changes in the worker directory.

The kit records the known upstream `do_div` SyntaxWarning
only for the exact rule digest, warning text and location. Other Python
warnings block completion. Review [macro limitations](COVERAGE.md#macro-coverage)
separately from findings.

## Compilation database checks

Provide fully expanded actions. Dependency and output arguments such as
`-MFfile.d`, `-o file.o` and `-Wp,-MMD,file.d` are removed before compiler
probes and Clang analysis. Mixed dependency lists and unsupported side
outputs fail preparation. This includes GCC diagnostic files such as
`-fdiagnostics-format=sarif-file` and custom output sinks other than text
on stderr. For a prefixed cross compiler Clang uses the
compiler's `-dumpmachine` target unless the action supplies an explicit target.
Check each action's `added` and `removed` groups for translated options.

OSA-K accepts both `--param NAME=VALUE` and `--param=NAME=VALUE` in
compiler actions. The exported database keeps the original spelling and
argument order. A missing or malformed assignment fails input validation.

### Clang Static Analyzer

Install Clang. Set `CSA_CLANG` to select the executable. CSA analyzes the
configured compilation units using real kernel and system headers.
Specify the checker names or families in `checkers`, for example
`["core", "unix"]`. OSA-K passes the list to Clang and verifies that
each entry is active. Clang also enables its own native checkers.
Use `osa-k policy show csa` for the project list and `checkers.log` for
the active inventory on this version of Clang.

### clang-tidy

Install clang-tidy and PyYAML with LibYAML support (`clang-tools-extra` and
`python3-pyyaml` on Fedora). Set `CLANG_TIDY` to select the executable.
List the exact checks in `checks`, for example
`["bugprone-sizeof-expression"]`. Each name must be unique and belong
to the `bugprone-` or `linuxkernel-` family. The driver requires every
selected check to appear in the native inventory.

Declare individual C comparison functions and regular expressions for
functions whose return value must be used. For example, a project can
add these fields to `clang-tidy/config.json`.

```json
{
  "string_compare_functions": ["sample_cmp", "sample_ncmp"],
  "checked_functions": ["^::sample_(get|open)$", "^::sample_copy$"]
}
```

OSA-K appends these lists to the native `StringCompareLikeFunctions`
and `CheckedFunctions` options using their native separator. The associated
checks must be enabled. Use `check_options` for other settings. Test the
actual diagnostics with representative calls when changing API names.
For warnings in reviewed expansions, see
[macro exceptions](EXCEPTIONS.md#clang-tidy-macro-exceptions).
A valid option alone cannot confirm that a function matches.

Both Clang drivers process every selected compilation command by default,
including repeated builds of one source. Use `--scope NAME` to select a
single declared build target, for example `osa-k run csa --scope library`.
A target-specific export can only supply the matching scope. A combined
export can supply either a named scope or the full scan. `run all` always
requests a full scan.

The Clang frontend runs without linking. OSA-K records and removes
`-Wl,` linker arguments that can trigger unused-argument failures under
`-Werror`. Compiler warnings, target features and unknown switches still
reach Clang. A frontend error makes the analysis incomplete.

For GCC builds with KASAN, CSA and clang-tidy keep
`-fsanitize=kernel-address`. They record and remove the numeric
`-fasan-shadow-offset` and GCC instrumentation parameters for globals,
stack, allocas, the kernel memory intrinsic prefix and the call threshold.
Other `--param` assignments pass through to Clang.

### Project Clang headers

Declare project-owned models in `project.json` when CSA and clang-tidy need
a header that the original compiler does not use. Keep the model out of
the build and compilation database. ProjectOps exports the original
commands and target labels. No Clang executable is needed for this export.

```json
{
  "clang_includes": [
    {
      "path": "scripts/analyzers/kernel.h",
      "targets": ["ks"],
      "source_dirs": ["src"],
      "builtin_headers": true,
      "reason": "Provide the compiler size type to kernel actions without system headers."
    }
  ]
}
```

Only `path` and `reason` are required. Paths follow the same root, uniqueness,
subtree and directory exclusion rules as [checker headers](#project-checker-headers).
Omit `targets` for all targets or supply distinct names from the project
target map. Omit `source_dirs` for all directories. Both filters must
match when present. Each selected compilation of a shared source is
evaluated independently. The [mixed example](../examples/mixed/) applies
the model only to the kernel action for that source.

The drivers append one absolute `-include` pair per match in declaration
order. By default they keep the original header search flags.
With `builtin_headers: true`, they replace an explicit `-nostdinc` with
`-nostdlibinc` on those actions. Each frontend supplies its own builtin
headers while standard library paths stay disabled. Existing explicit
include paths remain in effect. An explicit `-nobuiltininc` conflicts with
the request and fails preparation. Missing includes or frontend errors
make analysis incomplete.

`project validate` and `policy show` consider every target. A scoped probe
or run only requires models active for that target, even with a combined
export. Keep architecture guards inside the header. Check
`tool_setup.clang_includes` and `native_files_sha256` in `policy.json`.
Changes to active model contents across planning, command preparation
or completion fail the run.

Clang-tidy checks [`NOLINT` declarations](EXCEPTIONS.md#clang-tidy) in
active models even outside the source roots. `policy exceptions clang-tidy`
lists declarations across targets. A scoped run includes only the models
active for its target.

### Compiler warning exceptions

To limit a clang-tidy compiler warning exception to one source or header,
use the primary diagnostic path relative to the project root.

```json
{
  "compiler_warnings": [
    {
      "id": "clang-diagnostic-cast-function-type-strict",
      "requires_flag": "-Wcast-function-type",
      "file": "src/callbacks.c",
      "reason": "Callback registration uses a checked opaque handle."
    }
  ]
}
```

The warning ID and original compiler option must both match. A later
explicit opposite option cancels the match. For example, `-Wsign-compare`
or `-Werror=sign-compare` overrides `-Wno-sign-compare`. OSA-K does not
expand compiler-specific option groups such as `-Wextra`. An argument
passed to another tool, such as `-W` in `-Xassembler -W`, does not qualify.
Omitting `file` applies the exception to every matching action. An explicit
path must match exactly. A translation unit including a header and a macro
expansion note cannot substitute for the primary location. A frontend
error always fails analysis. Use [policy audit](AUDIT.md#audit-a-saved-run) to review
observed matches before extending or removing an exception.

### Diagnostics in imported headers

CSA and clang-tidy normally report warnings from imported project headers
even when the source exclusions omit that library's own commands. A project
can add this entry to the tool's `external_diagnostics` array alongside any
`kernel` rule.

```json
{"origin": "excluded_headers", "reason": "Audit imported headers separately"}
```

This covers analyzer findings whose primary location resolves to a `.h` file
inside the checkout and matches an active `exclude_directories` or `exclude_files`
rule. It honors `unless_env`. Temporary exclusions from `extra_exclusions_env`
alone cannot authorize a suppression. A note or macro expansion in such a
header cannot excuse a warning at a consumer location. Compiler diagnostics,
external paths, build errors and incomplete analysis are unaffected by this
rule. OSA-K keeps the original findings, the matching exclusion reason and
the policy justification in the declarations. Native execution and the
coverage denominator stay unchanged.

### Cppcheck

Install **Cppcheck 2.22 or newer** and the compiler used to build the
project. OSA-K uses XML v2 reports and the native
diagnostic catalog to validate inline exceptions. Both `project probe`
and `run` check the version. The driver uses the same absolute executable
path for the diagnostic catalog and every analysis batch, even when
`PATH` contains relative directories. Keep `*` and `?` out of the checkout path
because Cppcheck would interpret them as wildcards in suppression patterns.

Set `check_level` (`reduced`, `normal` or `exhaustive`) and `inconclusive`
explicitly. List the selected categories in `enabled`. Include
`missingInclude` so missing headers cannot silently invalidate coverage.
The other available categories are `warning`, `performance`, `portability`,
`style`, `information` and `unusedFunction`. List each category once.
The policy rejects `all` and comma-separated entries.

Include `unusedFunction` in `enabled` to check for unused functions.
OSA-K passes it only to the first batch of each full profile, including
a profile selected by a header. An individual C file or a later batch
lacks the full call context. Omit the category if external callers
are missing from the analyzed sources.

Run all profiles or select a profile and an optional file. OSA-K passes GCC
parameters unchanged to the original compiler when probing its builtins,
ABI and features. An unsupported parameter can fail that probe.

Kernel profiles derive bitfield byte order from the selected compiler.
For configuration macros visible only after preprocessing a translation
unit, list explicit names in `build.source_macros`, for example
`["API_LEVEL", "IS_ENABLED"]`. OSA-K runs the source preprocessor for
those actions, imports only requested definitions that exist and records the
probe output. This can add a compiler invocation per command.

Each batch retains `analysis.xml`, progress and the
native checker report. The checker report must show at least one active
checker and a successful critical-error assessment. Cppcheck explicitly
enables missing-include diagnostics. To review a particular system header,
supply a group in `omitted_system_headers`.

```json
{
  "omitted_system_headers": [{
    "profiles": ["driver"],
    "source_roots": ["src"],
    "dependency_headers": [],
    "headers": ["linux/types.h"],
    "reason": "The driver model provides the fixed-width types used by this target."
  }]
}
```

Use exact normalized names. Each exception matches the profile, angle
include, file and line. An explicitly listed diagnostic dependency directory
also admits tracked headers outside the project source roots. The report
fingerprints these headers. Nested project roots still need their own entry.
A tracked symlink and its target share one declaration when the group
covers both paths. A link can point from a project source directory to
an imported header or in the opposite direction. A project link to an
imported header supplies a name for matching diagnostics without adding
the header to the project's compiler inputs. Excluded or untracked project
links cannot supply names. Listing only the link cannot authorize its target.

For `dependency_headers`, each userspace command must belong to a listed
source root to receive the exception. When commands in one batch share
an SDK header, an omission must be approved for every command that can see
the site. For example, `<sdk/api.h>` with `-I/opt/ext` and `<api.h>` with
`-I/opt/ext/sdk` can select the same file. Cppcheck also sees that file
through `"api.h"` with `-iquote /opt/ext/sdk`. OSA-K uses the compiler's
angle and quote-only search directories and Cppcheck's combined list
to identify the shared file. Only omissions common to all commands
apply. A quote-only path can match a reviewed SDK header, but cannot
satisfy a required angle include. Conflicting compiler and Cppcheck
paths for a declared external header block analysis.

OSA-K also validates inline declarations in the selected compiler inputs,
including generated files ignored by Git. The saved policy and audit
include these declarations.
Unknown missing headers, quoted local includes and truncated configurations
block completion. Keep advisory findings visible through `advisories`.

Each advisory identifies an exact diagnostic ID, profiles and a reason.
Use `file` for a project-relative file pattern or `dependency_header`
for one logical userspace header name. For example, an installed SDK can
provide unused inline helpers.

```json
{
  "advisories": [
    {"id": "unusedFunction", "dependency_header": "sdk/list.h",
     "profiles": ["app"], "reason": "The SDK defines optional inline helpers."}
  ]
}
```

All commands in the batch must resolve that name to the same external
file in the compiler and in the adapted Cppcheck search. This rule
adds no headers or include paths. Missing, shadowed or ambiguous names
grant no exception. Only diagnostics located entirely in that header
qualify. Errors and analysis integrity diagnostics remain blocking.
The report retains the external location, header digest, profile, batch
and reference to the original declaration for `policy audit`.

Use the `core` profile in the [compiled project](../examples/compiled/).

```sh
osa-k run cppcheck --profile core src/library.c
```

See [target and profile selection](PROJECT_INTEGRATION.md#supply-compiler-context)
for shared headers and kernel inputs. Use
[`report findings --grouped`](REPORTS.md#inspect-saved-diagnostics)
to review repeated diagnostics across profiles and batches.

## Kbuild checks

Install the native checker and the dependencies needed by the project's
kernel build. The project implements [`kbuild_check`](PROJECT_OPS.md#kbuild_check)
and supplies the absolute path to the same tree in `KERNEL_BUILD`.
Both drivers run that tree's `scripts/checker-valid.sh` when present.
An invalid tree or a failed probe stops the check before the module build.
The [external module example](../examples/kbuild/) shows how to pass the
checker to Make. Both drivers accept at most one explicit module source
or header. Their diagnostic filter applies after the complete sequence of
configured module builds. Checker calls for project code receive
`-fmax-warnings=unlimited` before the filename. Capability probes retain
their original arguments. A diagnostic cap still makes a run incomplete.

Each Kbuild checker call starts a Python process. If a CI job makes
many calls, it can precompile OSA-K once in a fresh, writable checkout
before mounting it read-only. Use the same interpreter as the job.

```sh
python3 -m compileall -q --invalidation-mode checked-hash osa_k
```

This step is optional. Include its cost when comparing total job times.
Keep the generated bytecode local to the job.

### Project checker headers

When both checkers need a project type or API model, declare it once in
`project.json`. Use `source_dirs` to restrict the model to the relevant inputs.

```json
{
  "checker_includes": [
    {"path": "scripts/analyzers/types.h", "reason": "Declare shared compiler types."},
    {
      "path": "src/vendor/models/vector.h",
      "source_dirs": ["src/vendor/encode", "src/vendor/decode"],
      "reason": "Model vector intrinsics used by the library codecs."
    }
  ]
}
```

Paths are normalized and relative to the project root. Declare each header
once. By default it applies to every module source checked by Sparse or
Smatch. To restrict it, set `source_dirs` to a nonempty list of distinct
directory paths. Each covers its subtree. OSA-K matches the resolved primary
source of each Kbuild call, even when a file argument limits diagnostics.
Overlapping directories add the header only once.

Directory exclusions apply before validation. For example, excluding
`src/vendor` disables the second header above. A checkout without that
library can pass `project validate`. If an `unless_env` opt-in restores
either directory, the header must resolve to a regular file inside the
checkout. Missing directories or a build that omits an object do not
disable a header. Use the same environment for validation and analysis.

Use C preprocessor guards to limit a model to the relevant architecture.
A model can improve parsing while hiding behavior in the real implementation.
Keep its declarations and tests with the project.

OSA-K appends ordered `-include` pairs after the supplied checker flags and
before the source argument. Only module checker invocations receive them.
The compiler, kernel capability probes and Smatch's data directory are
unaffected. Keep these headers out of `CF` because Kbuild may forward
that variable to its own capability probe.

Inspect `tool_setup.checker_includes` in `policy.json` or `osa-k policy
show sparse --format json`. Scoped entries record both `source_dirs` and
`active_source_dirs`. An empty active list means OSA-K skipped the header
without reading it. The configuration fingerprint covers the declarations,
their order, the effective directories and the contents of active headers
in `native_files_sha256`. Transitive includes are outside this check. Keep
the checkout stable during analysis.

### Sparse

Put `sparse` on PATH. The driver matches Kbuild `CHECK` steps with
per-input records to detect missed checks.

### Smatch

Put `smatch` on PATH and keep its data files available. All modules share
one model directory. Set `SMATCH_DATA_DIR` to an absolute path or a path
relative to the project root. Otherwise OSA-K searches `smatch_data` at
the project root, then the Smatch installation and the user's share directory.
The driver uses kernel mode and applies project
model extensions to temporary data without modifying the installation.

## Limit parallel jobs

```sh
osa-k run all --jobs 8
osa-k run coccicheck --jobs 2
```

`--jobs N` takes precedence over `BUILD_JOBS`. Both accept positive integers.
If neither is set, OSA-K uses the number of CPUs available to the process,
falling back to one. The limit controls CSA and clang-tidy workers, Cppcheck
jobs and concurrent Coccinelle processes. ProjectOps receives the same value in
`BUILD_JOBS` for builds, including Sparse and Smatch. Checkpatch runs a
single native command at a time. Splitting a file scan between processes
resets native CamelCase tracking and can change the findings.
`run all` runs analyzers in sequence.

Coccinelle shares the limit across rules. Each pair of a rule and a file
group runs in its own process. Changing the limit leaves the groups and
their input order intact. Cppcheck applies the limit inside each native
batch and runs batches in sequence.

To tune a host, compare the [phase measurements](REPORTS.md#phase-measurements)
for the same inputs, policies and compilation database under similar load.
Try the number of physical cores and the number of logical CPUs available
to the job. More workers can increase CPU time without reducing elapsed
time. Check coverage and findings before accepting a faster run.

## Share compiler commands

CSA, clang-tidy and Cppcheck require a compilation database. The project
can provide it through [ProjectOps](PROJECT_OPS.md) or you can pass
`--compile-commands FILE`. Include `--compile-manifest FILE` from the same
export for multiple targets or for a full scan with
[required build sources](PROJECT_OPS.md#required-build-sources). Relative paths start at the
caller's working directory. Regenerate both files when sources, headers
or build settings change.

| Invocation | Exports requested |
| --- | --- |
| `project compile-commands` | One export of the requested target or the combined build by default |
| `run all` | At most one export shared by all consumers. See [the resolved plan](PROJECT_CLI.md#plan-a-build). |
| `run csa` or `run clang-tidy` | One combined export or one named target with `--scope` |
| `run cppcheck` | One [target](PROJECT_INTEGRATION.md#supply-compiler-context) or one combined export for all active profiles |
| Any of these `run` commands with `--compile-commands FILE` | Zero exports |

Before building, OSA-K validates each tool's configuration and determines which
profiles need commands. Only checks missing inputs request an export.
An explicit `--compile-commands` supplies all database consumers.

A failed shared export blocks its consumers. Checkpatch and Coccinelle read
sources directly. Sparse and Smatch each request a Kbuild pass even when
a database is supplied. Separate invocations can [reuse a single export](PROJECT_CLI.md#share-one-export-across-jobs).

```sh
set -e
osa-k project compile-commands --output compile_commands.json --format json > export.json
osa-k run all --compile-commands compile_commands.json --compile-manifest export.json
osa-k run cppcheck --compile-commands compile_commands.json --compile-manifest export.json
```

Cppcheck uses the actual commands for both module and userspace inputs.
Missing compilation context fails the check. See [coverage and input selection](COVERAGE.md)
for how inactive module files and selected files are handled.
