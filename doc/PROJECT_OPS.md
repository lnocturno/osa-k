# ProjectOps

A project describes its build through a small set of commands in
[project.json](PROJECT_INTEGRATION.md#describe-the-checkout). The project owns
the build graph and decides which objects belong to each target. OSA-K runs
the commands, validates their outputs and owns the compilation database,
manifest, checker processes and reports. Source-only projects can omit
`ops` entirely.

## Register build commands

The top-level `version: 1` in `project.json` covers the operation definitions.
Register just the operations the project supports. This example uses a Make
target for build settings, a project exporter and a native module check.

```json
{
  "targets": {"ks": "kernel", "us": "userspace"},
  "build_variables": ["KERNEL_BUILD", "CC"],
  "ops": {
    "commands": {
      "build_context": {
        "command": ["make", "--no-print-directory", "-s", "analysis-context"]
      },
      "compile_commands": {
        "command": ["python3", "scripts/export.py", "{scope}", "{output}", "{log}"],
        "lock": "build/.module.lock"
      },
      "kbuild_check": {
        "command": ["make", "--no-silent", "-k", "check", "C=2", "V=0", "CHECK={checker}"],
        "lock": "build/.module.lock"
      }
    }
  }
}
```

Each `command` is a nonempty argument vector. The first token identifies
an executable. Operations run at the project Git root in a child process.
Use paths relative to that root, including when using `--config-dir`.
There is no shell expansion. A placeholder occupies one argument or the
entire value after an equals sign. All placeholders shown above are
required. A Kbuild command can request `{log}` and `{module}`. Use
`{module}` whenever the project builds multiple modules.

Use the same optional repository-relative `lock` for operations which
share mutable build outputs. OSA-K holds an exclusive advisory file lock
across all steps of one operation. Cooperating builds must honor the same lock.
Acquiring it again in the command can deadlock. A lock does not preserve
generated headers between operations. Use a separate checkout per concurrent
job if a later build can replace inputs still needed by an analyzer.

`project validate --check-ops` checks explicit paths from the project root.
When a project supplies `build_context`, its environment may change `PATH`.
Validation defers bare executable names in subsequent operations and lists
them in `ops.deferred`. The context command itself must be available.
Without a context command validation checks every executable. It cannot
check a script argument or Make target. `project plan --format json` resolves
the requested operations without building. `project probe` also checks
selected tools and available resources. See the [automation CLI](PROJECT_CLI.md).

## build_context

This optional command receives no placeholders. Print a single JSON object
on stdout. Both fields are required maps of strings and may be empty.

```json
{
  "environment": {"KERNEL_BUILD": "/lib/modules/6.18/build", "CC": "gcc"},
  "metadata": {"variant": "default"}
}
```

OSA-K requests the context once when a build is needed. It passes
`BUILD_JOBS` and applies returned environment overrides to the dependent
operations and checks. The caller controls source selection, analyzer
overrides and verbosity. A context that changes an exclusion variable,
`CSA_CLANG` or `V` fails validation. Use `metadata` for
reportable, project-specific facts. List the effective build variables
to record in `build_variables`. Only publish values intended for reports.

A Kbuild check needs an absolute `KERNEL_BUILD` in the resulting environment.
Select the same tree as the module build. The context itself need not
build the module or prepare the tree. See the [Kbuild example](../examples/kbuild/).

### Required build sources

An independent inventory can catch missing commands even when all
exported inputs finish. Set `required_source_targets` on the `build_context`
command to a list of declared targets. Derive the paths from the selected
build's requirements, for example the test objects selected by Make before
collecting the actual compiler commands. For `["ks"]` the context output
could be the following object.

```json
{
  "environment": {"TESTS": "y"},
  "metadata": {"variant": "debug"},
  "required_sources": {"ks": ["src/tests/core.c", "src/tests/io.c"]}
}
```

Return exactly one list of distinct repository-relative paths per
declared target, including an empty list when the build requires none.
Omit `required_sources` when no targets request this check. A missing
target or invalid path fails preparation. The producer keeps the requested
names until `compile_commands` finishes, then resolves symbolic links in
both the requirements and the compiler actions against the resulting tree.
Sparse and Smatch resolve the requirements after their Kbuild checks.
Two aliases for one file in the same target count as a duplicate.
Each exported target must have a command for every required path.
OSA-K records the resolved lists in the bound producer, so a supplied
export needs no second call to `build_context`.
[Full scans](COVERAGE.md#source-inventory) check completion separately.

## compile_commands

The project receives a declared target name or `all` as `{scope}`, and
fresh absolute output and log paths. Write a regular build log, then
publish the [ordered action document](../schemas/compilation-actions.schema.json)
at `{output}` and exit zero only after checking the entire requested build.

```json
{
  "scope": "all",
  "commands": [
    {"target": "ks", "entry": {
      "directory": "/work/lib", "file": "src/shared.c",
      "arguments": ["cc", "-D__KERNEL__", "-c", "src/shared.c"]
    }},
    {"target": "us", "entry": {
      "directory": "/work/lib", "file": "src/shared.c",
      "arguments": ["cc", "-fPIC", "-c", "src/shared.c"]
    }}
  ]
}
```

- Derive expected objects independently of the collected commands. Check
  build status even when partial outputs exist. Reject stale or missing
  objects, unexpected substitutions and missing configurations. A project
  may use a fixed, documented configuration for analysis.
- Preserve order, repeated compilations, flags and working directories.
  Supply exactly one of `arguments` (preferred) or a shell-quoted `command`.
  OSA-K strips bare `env`, `ccache` and `sccache` prefixes, including
  chains and absolute paths, before publishing and hashing the direct
  compiler argument array. Only use these prefixes when transparent.
  Resolve any launcher options or environment assignments in the project.
  Expand response files before export, including option operands.
  Keep all source files inside the project and generated inputs available.
- Every requested target must contribute commands. Assign a target to
  each entry from the build that produced it. A source may appear in
  several targets and multiple times within one target. Build membership
  cannot be inferred from a path or a preprocessor definition.
- On failure retain available build diagnostics and exit nonzero. An
  incomplete output or a missing log cannot produce a successful export.

OSA-K validates every entry and serializes the standard database and
[manifest](PROJECT_CLI.md#export-a-database). Projects need no digest code
or OSA-K imports. An independent exporter can still write a conventional
database for other tools by extracting the ordered entries. Keep the
same collection and completeness checks in both cases.

See the [single target](../examples/compiled/scripts/analyzers/project_ops.py)
and [mixed build](../examples/mixed/scripts/analyzers/export.py) examples.
The mixed Makefile has a deliberately bounded recipe format. Use a build
system's structured output where available. Parsing arbitrary Make logs
is outside this contract.

## kbuild_check

Run a real checker pass for the active module configuration. The command
must propagate the build status, preserve visible `CHECK` announcements
and force checking of every eligible compilation even on an incremental
build. Pass `{checker}` as a standalone argument to expand the entire
argument vector or use `CHECK={checker}` for GNU Make. OSA-K quotes the
vector for the latter and escapes Make dollar references. Keep the
checker opaque and pass through Kbuild arguments and exit codes.

List dependent module directories in build order in `project.json`.
OSA-K runs the same command once per directory and expands `{module}`
to the absolute directory for that step. This fragment passes it to a
project Make target that accepts `MODULE` and forwards `CHECK` to Kbuild.

```json
{
  "modules": ["core", "transport"],
  "ops": {
    "commands": {
      "kbuild_check": {
        "command": ["make", "check", "MODULE={module}", "CHECK={checker}", "C=2", "V=0"],
        "lock": ".osa-k/kbuild.lock"
      }
    }
  }
}
```

Each step needs visible `CHECK` lines for its own inputs. Print absolute
paths or paths relative to that module. A module is the base directory
for a build step. Its inputs may include shared files elsewhere in the
project, within the analyzer's configured scope. Announce a shared file
once per compilation in each step that builds it. Keep Kbuild's original working
directory for each checker call so its relative diagnostics resolve correctly.
The project owns kernel configuration, generated headers and symbol dependencies.
Each step has its own log and checker records under `step-N/`.

OSA-K captures combined output in the checker log. It reconciles announced
steps with per-call records, including repeated calls. Checker capability
probes, skipped inputs and build failures are separate. A successful Make
exit alone cannot establish coverage. Filtering diagnostics to one file
still requires the full physical pass. See [checker headers](ANALYZERS.md#project-checker-headers)
and [coverage](COVERAGE.md).
