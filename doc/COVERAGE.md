# Understand analysis coverage

Read `coverage` in each [run record](REPORTS.md#machine-readable-results)
alongside `sources.json`. A shared source compiled for two targets can
contribute two completed commands and one distinct path. To require a
complete scan, [verify the invocation](REPORTS.md#verify-an-independent-run)
with `--require-full --require-coverage`.

## Units of work

`coverage` is null when no measurement is available. Otherwise `unit` identifies
the work being counted. `selected` counts the requested units, `completed`
counts confirmed completions, and `failed` equals `selected - completed`.
A nonzero gap makes the check incomplete. `excluded` records known omissions
outside the selected count. The denominators differ by analyzer.

| Tool | Unit | Meaning |
| --- | --- | --- |
| Checkpatch | `file` or `patch` | Requested file checks or patch inputs and the native reports received. |
| CSA and clang-tidy | `translation_unit` | Selected compilation commands, including repeat compilations of one source. |
| Cppcheck | `translation_unit` | Selected commands in each profile batch. Only completed batches without execution failures contribute completions. |
| Sparse and Smatch | `translation_unit` | In-scope Kbuild `CHECK` steps matched to individual checker records. |
| Coccicheck | `rule` | Rules run over the selected files. Rule output lists individual handled and missing files. |

For the three compilation database consumers, `excluded` counts compiler
actions omitted by policy within the requested target, source roots and
file selection. Commands from other targets and paths without commands
contribute zero. Cppcheck plans all batches before execution. If a batch
fails, its unfinished commands and later unstarted batches remain in
`selected - completed`.

The Checkpatch full and diff summaries also count source paths before and
after policy exclusions. A working tree diff with 95 selected paths is one
patch. Its single native summary confirms one patch completion. It cannot
establish 95 independent file completions. Diff path counts include deleted
paths and treat a rename as deletion and addition. Commit mode records the
union of selected paths across commits. A submodule link can contribute
to a patch without contributing a source path. Native patch counts remain separate.

Counts describe execution within the configured scope. They do not prove
that all tracked files are built or all possible configurations are exercised.
Read the outcome and failures even when `failed` is zero.

## Source inventory

Every managed driver that returns a result writes
[`sources.json`](../schemas/sources.schema.json). Its `coverage`
mirrors the native units in `run.json`. The path lists contain distinct,
sorted, project-relative paths. An empty list means no paths in that set.
A null list means the driver could not measure it. Early failures can leave
these artifacts absent.

| Field | Interpretation |
| --- | --- |
| `basis` | `tracked` uses configured roots and suffixes, `requested` uses explicit files, `changed` uses the working tree diff, `commits` uses a revision range, `build` uses compiler or Kbuild inputs and `unknown` includes stdin. |
| `selection` | The worker's resolved inputs. For Checkpatch revision ranges, `base` is the resolved commit ID. |
| `selected` | Paths sent to the tool or represented in selected work. A repeated compilation or repeated change still contributes one path. |
| `excluded` | Known project paths omitted from the selection. For tracked and changed files, combine these with `selected` to recover the candidates before exclusions. Build drivers report known omissions within the chosen build scope, including inactive sources where available. |
| `completed` | Paths with evidence for all selected actions. A patch completion cannot establish file completion. Headers included through other inputs have no independent compiler action. |
| `patches` | Ordered SHA-256 digests of the exact patch bytes supplied to Checkpatch, with commit identities for commit mode. |
| `input_sha256` | Digests of observed tool inputs, keyed by type and scope. Availability depends on the driver and how far the run progressed. |

For a full selection, the verifier also checks
[`required_coverage`](PROJECT_INTEGRATION.md#enable-tools) against completed
paths. Passing a named group establishes at least one match. It cannot
establish that every source in the group was built.

### Selection and build targets

`selection.mode` describes the requested work (`full`, `files`, `diff`,
`commits`, `stdin` or `rule`). File selections pair the requested project
names in `files` with their destinations in `resolved_files`, in the same
order. A path containing `..` is rejected if normalizing it changes the
destination. For a name starting with a dash, pass `./-unit.c` or its
absolute path. The worker rechecks the destination of the recorded
`-unit.c` relative to the project root. Checkpatch requires a completion
for each requested name.
Offline compilation verification uses the destinations recorded at planning
time. Other selectors include `base`, `profile`, `scope` and `rule`. An
explicit Clang scope of `all` normalizes to a full selection.

For database consumers, `compilation.targets` maps
active profiles to build targets. Clang uses one entry keyed by its scope.
`compilation.origin` is `supplied` or `shared`. Both record the absolute
`database` and optional `manifest` input paths. A single consumer also uses
the coordinator's shared export when it needs a build.

## Compiler actions and source paths

When compiler inputs are available, `sources.json` includes a `compilation` object. Its `inputs` array has one entry per Cppcheck profile
or Clang build target. Each row names the `target`, optional profile and
`database` key used in `input_sha256` under `database/` and `command_targets/`.
`total` is the length of that database. Several rows can reference the same
database, so never sum their totals. `verified` indicates a checked export
or manifest. A bare external database supplies no proof of completeness.
Such a run can demonstrate positive coverage of the supplied commands.
It cannot satisfy `--require-full` or establish unused exceptions in a full audit.

The row's `selected`, `completed` and `excluded` arrays contain zero-based
indices in the original database. Count repeated commands separately.
`sources` and `policy_excluded` list distinct paths. Of the eligible paths
missing from this row, `other_targets` lists those known only in another
target and `missing` lists the rest. The four path lists are disjoint
within a row. A successful Cppcheck profile with tracked inventory has no
missing paths, including paths found only in other targets.

Across all rows, `sources.json.selected` contains each path only once.
All selected actions for a path must finish before it enters `completed`.
The following lists under `compilation` partition the top-level `excluded` paths.

| List | Meaning |
| --- | --- |
| `policy_excluded` | A requested command was excluded by policy. |
| `other_targets` | A command exists outside the selected targets. |
| `inactive` | No command exists in the verified inventories of all declared targets. |
| `unobserved` | No command was seen and target evidence is incomplete. |

Clang result rows include the zero-based `command_index`, `target` and
`kind`. The last two can be null for a bare database without declared
targets. Cppcheck batches record `build_target` and `command_indices`.
Indices refer to the original database before filtering or adaptation.
For a restricted Clang scan, `other_targets` lists eligible tracked sources
present only in other targets of the supplied database. `unconfigured`
lists eligible tracked sources missing from that database altogether.

A full Clang check requires at least one selected C command for every
declared target. A scoped check requires one for the requested target.

Cppcheck passes an adapted compilation database to the native tool. With
[active target inventory](PROJECT_INTEGRATION.md#supply-compiler-context),
sources absent from this build appear in `not_in_project`. With tracked
inventory, missing commands fail the profile. An explicitly requested C
file must have a command in the selected build. Empty databases, unusable
commands and missing compiler context fail the check. A `tracked` profile
with no eligible C files can skip native execution when another profile
runs. A `target` profile with eligible roots needs the export even when
Git lists no C files. Generated inputs count towards completion.
For an explicit C file, the checked profile still has an inventory
row even when only another target supplies the command. A request that
leaves all profiles empty fails unless the input was excluded by policy.

Cppcheck reports completion by filename. For repeated compilations, each
successive occurrence of a file goes into a separate native invocation.
`batch` and `batch_count` identify these runs within the profile.
The final progress counter must show completion. A single input can
omit the counter if Cppcheck announces that input and all other
completion checks pass. An explicit incomplete counter always blocks
completion.
Only the first batch is eligible for the whole-program `unusedFunction`
check because later batches can contain a subset of the sources.

### Cppcheck call context

An optional [profile list](ANALYZERS.md#cppcheck) supplies additional
callers for the first batch of a full profile, including a header selection.
OSA-K keeps the native Cppcheck input set unchanged. After the primary
batches complete, it probes **every** exported action for each listed source
in the profile's target. A bare compilation database cannot prove target
membership. A file built only for another target is missing here.

The corresponding `sources.json` entry in `compilation.inputs` records
`call_context.selected` and `completed` as ordered export indices, `missing`
as required paths and `actions` as attempted probes. These commands do
not increase translation-unit coverage or satisfy `required_coverage`.
Failure of a required probe preserves completed primary work and leaves
the native findings in force. See [report evidence](REPORTS.md#cppcheck-call-evidence).

A positive match requires a direct GCC edge located in the dependency C
file to a local definition in an owned header. The canonical header path,
line, column and function name must match the Cppcheck XML location and
its single symbol. Missing locations, external declarations, recursion,
indirect calls without a resolved edge and same-name functions elsewhere
provide no evidence. Optimizations such as forced inlining can erase
edges. A call in a configuration outside the export cannot be observed.
Without a matching edge the original diagnostic keeps its existing status.

## Macro coverage

For completed Coccinelle checks, `sources.json` and the audit expose
`coccinelle.coverage_limits`, `coccinelle.tool_warnings` and
`coccinelle.skipped_rules`. A limit groups
a definition and parser message by file and line. It preserves the macro
name, exact definition SHA-256, policy reason, total occurrences and counts
per rule. Worker records retain each native excerpt. Compatibility notices
include the exact rule, message, reason and occurrence count.

A rule can encounter an in-scope header while checking a single C file.
Its macro limits are checked against the saved source policy. The header
does not increase the count of selected or completed primary inputs.
OSA-K prefers the exact definition and surrounding context when matching
a native excerpt. If the best match is ambiguous, the run is incomplete
and the worker reports the candidate lines without assigning a digest.

[Compare these limitations across runs](AUDIT.md#compare-macro-coverage) to track changes even when both verdicts are clean.

## Tool-specific coverage limits

### Sparse and Smatch

Kbuild inventories include unobserved sources and known paths skipped by
policy. The checker resolves each input from its working directory before
matching file and directory exclusions. The native arguments remain in
the checker record alongside the resolved path and any exclusion reason.
Multiple skipped calls can refer to one excluded path.

Findings come only from individual checker output. Failed or
unfinished checks, frontend errors and missing Kbuild `CHECK` results fail independently
of diagnostic selection. Build messages, including `pahole` version mismatches,
are separate and non-blocking when `make` succeeds. Real build failures still fail.
The summary separates the full Kbuild pass from diagnostic selection.
The ordered `kbuild` array in `sources.json` lists each module, its
announced paths and the working directory, path and completion flag
of each eligible call. In an incomplete step, `announced` or `calls` may
be empty. Completed steps require positive evidence from both lists.
The verifier checks the module sequence, per-step
path multiplicities and selected translation-unit counts. Two sources
with the same basename in different modules count independently.
A shared source compiled in two steps also counts twice. Each step must
supply its own evidence, including for paths outside its build directory.
The source scope and policy exclusions apply across all steps.
A file completes only when every announced action for it succeeds without
frontend errors. The summary lists physical completions separately.
Coverage counts only selected C inputs. A header selection can filter
diagnostics. It cannot prove that a translation unit included that header
and fails `--require-coverage`. An explicit C file absent from the build
adds one unmet requirement to `run.json` coverage and makes the result
`incomplete` even if all physical actions passed.
The tool artifact (`sparse.json` or `smatch.json`) lists selected C files
with neither a step nor a record in `not_built`. This cannot establish why
a file was absent, particularly when Make failed. A step missing its record
remains a coverage failure.

Smatch applies project models to temporary copies of installed data. Use
`SMATCH_DATA_DIR` if data autodetection fails.

### Clang Static Analyzer

CSA analyzes each configured translation unit with real headers, without CTU.
The optional kernel policy separates findings in kernel trees identified
from Kbuild's forced includes. CSA and clang-tidy also support an explicit
[imported header policy](ANALYZERS.md#diagnostics-in-imported-headers). Module findings, including
module call sites into the kernel, remain blocking. Missing reports, failed commands and disagreement
between native diagnostics and plist results also fail. Build warnings remain visible.
Build failures block. GCC-only code-generation switches are removed and recorded per
command. Both Clang drivers retain the original argv in `original`, the
native call in `command`, and the reasons for `added` and `removed` groups
in each native input record. The [Clang model policy](ANALYZERS.md#project-clang-headers)
affects the configuration digest independently of the export.
Coverage counts completed actions and cannot prove exhaustive path exploration.
Project ownership annotations can extend the native memory model. Their
accuracy depends on the annotated API and the enabled checkers.

### Cppcheck

The configured compiler supplies macros, dialect and ABI information.
OSA-K discovers feature queries in tracked sources, selected generated
files, retained project headers and all registered Cppcheck header models
(`.h`). A model can include another profile's header. Each profile still
forces only its own conditional model. OSA-K probes all commands in a profile
before starting its first batch, reusing equivalent probes. A failed
probe or a conflicting ABI blocks the entire profile, including when
the same input has two different compilation commands.
Kernel header bodies are omitted, while
generated configuration and version macros are preserved. Project models
can supply partial API and macro definitions. Cppcheck imports one include
list, so OSA-K maps `-iquote`, `-I`, `-isystem` and `-idirafter` to `-I`
entries in search order. Quote-only and system-header distinctions are
lost. Unsupported macro-only includes (`-imacros`) fail the check.
For declared external dependencies, the compiler's ordered search path
determines the header identity. When a userspace dependency is implicit,
OSA-K stages only the selected files outside the project. A writable
external directory is required only when copying a header. Files from one
search directory retain their relative layout for sibling includes.
Primary and secondary diagnostic locations refer to the original files.
A reviewed include site can have several native spellings for exit-code
suppression. A tracked alias and the canonical path share a single
declaration in the audit. Separate approvals for the same site can
still overlap. An unexplained exit 3 with only advisory diagnostics
is incomplete even if every input was announced. An exit explained by
validated unmatched inline declarations or exclusively by reviewed
dependency diagnostics still requires coverage, a successful checker
report and no unexplained tool output.
Unknown missing headers remain blocking. A full profile can enable
`unusedFunction` by policy. Checks of individual files cannot prove
whole-program reachability. Missing or critically incomplete native
checker reports fail analysis.

### Coccinelle

Parser hints preserve function bodies. Current source iterator
definitions expose their conditions and steps. No synthetic macro contexts are
generated. Macro bodies and `_Generic` associations are not exhaustively analyzed.
Policy can make errors confined to complete standalone source macro definitions
non-blocking. The report lists affected definitions and retains raw errors.
Invocation errors, partial definitions, surrounding function errors and incomplete
workers still fail. Hints do not validate compiler attributes, ABI or runtime behavior.
Rules without report mode are listed as skipped. Private rule repairs and exact
allowed tool warnings are recorded. Installed rules are unchanged. Use
`--jobs` to limit workers and `SPflags` for explicit native options.
Groups contain at most 32 files. For the same selected files, changing
`--jobs` changes only the number of simultaneous processes. File order
within each process stays fixed because spatch can learn names as it runs.
The driver starts each file containing a modeled iterator definition in
a fresh worker before parsing other files in that group. This avoids
reusing names inferred from earlier calls when parsing the definition.
Implicit `.cocciconfig` settings and native dispatch options are rejected.
