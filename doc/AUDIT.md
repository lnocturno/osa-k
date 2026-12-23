# Audit exceptions and compare runs

Use `policy show` to review the current configuration and
[exception declarations](EXCEPTIONS.md). Use `policy audit` to find
which declarations actually matched in a saved invocation. Audit reads
the recorded policy, so later edits to the checkout cannot change the
result.

## Inspect policy and exceptions

Run these commands from a configured project. Use the names of its enabled tools.

```sh
osa-k policy show cppcheck
osa-k policy exceptions cppcheck
osa-k policy show checkpatch --format=json
osa-k policy files smatch
osa-k policy validate
```

These commands inspect configuration, models and sources without importing
project Python or running native analyzers. Omit the tool name to inspect all
policies. `--format=json` selects machine-readable output. `show` prints
scope, options, models and exceptions. `exceptions` shows exclusions, disabled categories, native suppressions, non-blocking rules and
source comments, with reasons. Declaration counts are not matched-diagnostic counts.
Cppcheck's native suppression hit counts are unavailable. Inventories also identify
out-of-scope declarations. `files` lists eligible tracked files. See [coverage](COVERAGE.md) for what ran.

## Audit a saved run

Checkpatch and Coccinelle save the source declarations they read during
analysis in `policy.json`. For `--commits`, each entry identifies the
revision that supplied it. A checkout can have different declarations by
the time you inspect the report.

Select an analyzer and pass the invocation directory or its [archive](REPORTS.md#archive-an-invocation).
All seven analyzers support this command. It works offline,
including after changes to the checkout or policy. It accepts completed
`clean`, `findings` and `skipped` runs. Every report in the invocation must pass [verification](REPORTS.md#verify-an-independent-run).

```sh
osa-k policy audit checkpatch --run ./current
osa-k policy audit checkpatch --run ./current --baseline ./previous.tar.zst --format json
osa-k policy audit cppcheck --run ./profile --format json
```

The [audit response](../schemas/audit.schema.json) is informational. A valid
audit returns 0 even when it reports findings or unused candidates. An invalid
report or comparison returns 2. Retain the complete invocation. The reader
checks `policy.json`, `sources.json` and `findings.json.zst` against
`evidence_sha256` in `run.json`. It also checks that outcomes, selections,
coverage and diagnostic counts agree.
It checks each mode against the analyzer and inventory basis, and compares
the worker selection with the coordinator's request. The hashes detect
an accidentally mixed report. Authenticate the archive separately if needed.

Each declaration records how often it matched and how often the first-match
rule applied it. The audit includes file-wide exceptions, counts by rule and
top-level component, and pairs of intersecting source ranges or declarations
that matched the same diagnostic. `shared_hits` distinguishes observed overlap
from an intersection with no observed match. For clang-tidy, declaration hits
count individual actions, while rule and component totals count groups.
Every matching compiler warning and macro exception appears in policy order.

`native_declarations` lists clang-tidy NOLINT and Cppcheck inline suppressions. Native tools can discard these diagnostics before export.
Their state is `unobservable` and both hit counts are null. A visible Cppcheck
`unmatchedSuppression` notice is a separate diagnostic. It does not establish
how many times the original declaration matched.

| State | Interpretation |
| --- | --- |
| `applied` | The declaration supplied a reason for at least one suppression. |
| `shadowed` | All its matches also matched a higher-priority declaration. |
| `partial` | The observation cannot establish disuse, including a partial selection or a tool without a full-scan disuse rule. |
| `excluded` | The policy excluded this declaration's source. |
| `disabled` | The policy disabled the native category. |
| `deduplication_possible` | Checkpatch may have reported this CamelCase identifier earlier in another file. |
| `unused_candidate` | No match in a completed full scan. Review the scope, tool version and source before removing anything. |

Checkpatch and file-scoped clang-tidy compiler warning rules can produce
`unused_candidate`. For clang-tidy this requires a full scan and at least
one completed compilation of the named primary source with the required
flag. The declaration records this count as `eligible_actions`. A target
selection, an uncompiled file or an included header without its own
eligible command yields `partial` for zero hits. A hit can still establish
that the exception applied to a warning in a header.
Only declarations visible to the driver in the analyzed inputs and policy
participate. Use `policy exceptions` for the wider inventory. A full scan
covers the configured selection, which can still exclude entire directories.

## Compare runs

`--baseline` compares reports for the same project and analyzer.
`comparison.delta` is current minus previous in verdict units.
`native_delta` uses individual occurrences. `changes` compares occurrence
counts separately for active and suppressed findings. Match its SHA-256
fingerprints to `occurrences` for clang-tidy and to the finding otherwise.
The fingerprint uses analyzer, severity, rule, file, message, quoted context
and available action target, profile and source. Line number and command
index are excluded. A changed message, context or path can change the fingerprint.
Check `differences` for changes in selection, configuration, policy, tools
or revisions before attributing a delta to a code change.

### Compare macro coverage

Use the [Coccinelle observations](COVERAGE.md#macro-coverage) from two completed runs.

```sh
osa-k policy audit coccicheck --run current.tar.zst --baseline previous.tar.zst --format json
```

`coccinelle.skipped_rules` records each rule path relative to the rule
directory and its reason (`no_report_mode`). The verifier checks this
inventory against the excluded rule count and saved rule fingerprints.
`comparison.skipped_rules` lists paths `added` to or `removed` from this
inventory. Removal can also mean the rule disappeared from the directory.

`comparison.coverage_limits` lists `added`, `removed` and `changed` rule
counts. Line shifts alone do not add a limitation. Match by file, macro
name, body digest and message, pairing identical definitions in source
order. Editing a definition can remove one observation and add another.
`comparable` requires two full scans with no recorded input differences
apart from project revision. Inspect the differences and reproduction
gaps before interpreting changes. A missing observation cannot prove
that a parser issue was fixed. This audit never changes the verdict.

## Reproducing the selected inputs

For `--base` and `--commits`, use an unambiguous commit or ref. If a
branch and tag share a name, specify `refs/heads/NAME` or `refs/tags/NAME`.
For Checkpatch, keep the exact [native snapshot](ANALYZERS.md#checkpatch),
project and kit revisions and any local changes. Compare `selection.base`
and `sources.json` patch digests for revision-based runs. Preserve stdin
separately. The audit lists missing evidence in `reproduction.gaps`, including
dirty or unknown worktrees, external configuration and missing asset hashes.
An empty list cannot guarantee access to the original files or environment.
A digest alone cannot reconstruct a patch.

```sh
CHECKPATCH_PATH=/opt/checkpatch/scripts osa-k replay checkpatch \
    --root /path/to/clean/project --run ./current
```

Replay supports completed full, diff and commit-range checks on clean
project and OSA-K Git checkouts at the recorded revisions. Supply the original
scope environment and use `--config-dir` if necessary. Install the original
Checkpatch snapshot and matching versions of Perl and Git. Replay requires
hashes for all companion files, including `type_macros.checkpatch`.
It verifies the recorded inputs, resolves the range from the saved commit ID and starts
a new managed session. It never switches branches, downloads tools, executes
saved commands or imports environment values from the report. It compares
the resulting source inventory, coverage and complete diagnostics, including
suppression decisions. A match preserves status 0 or 1. Incompatible evidence,
unsupported modes, a different result or incomplete analysis return 2.
The new session records the analyzer verdict independently of the comparison.

Other drivers support offline comparison. Retain the actual databases,
headers, compiler installation, native models, rule files and kernel build tree
needed to repeat the run. `input_sha256` includes the exact database bytes
(`database/SCOPE`) and ordered labels (`command_targets/SCOPE`), along
with the export binding (`binding/SCOPE`) for verified inputs. It also covers selected Coccinelle
rules, option lists and composed builtins, Kbuild command lists, available
kernel settings and top-level Smatch model files. Full and explicit-file
Checkpatch scans record hashes for the selected source contents.
The audit flags unarchived external headers or kernel trees. Database bytes
and command arguments can contain absolute paths, so moving a build can
change their digests even when its source contents match.

OSA-K records `configuration_sha256` in `policy.json` and the
JSON output of `policy show` and `policy exceptions`. It covers the analyzer
name, absolute policy path, normalized rules, registration, operation file digest, resolved
settings and model contents. The driver
checks that fingerprint when it starts. A mismatch fails the run. The hash
does not identify the checkout, compiler commands, environment or source
contents. Inspect their separate records when comparing runs.
