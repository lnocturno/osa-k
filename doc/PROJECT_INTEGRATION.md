# Connect a project to OSA-K

OSA-K discovers a project from the selected Git worktree. Keep its description,
tool settings, models and optional build commands in the project repository.
A new project using existing tools requires no changes to OSA-K.

## Choose a starting point

Choose a [working example](../examples/README.md) by the inputs your project
provides. A single project can combine these groups.

| Project inputs | Configuration template | Tools |
| --- | --- | --- |
| Tracked files and rules | [Source](../examples/source/scripts/analyzers/) | Checkpatch, Coccinelle |
| Compiler commands | [Compiled library](../examples/compiled/scripts/analyzers/) | CSA, clang-tidy, Cppcheck |
| Shared sources across targets | [Mixed builds](../examples/mixed/scripts/analyzers/) | CSA, clang-tidy, Cppcheck |
| A kernel module build | [Kbuild](../examples/kbuild/scripts/analyzers/) | Sparse, Smatch |

Copy the chosen configuration into `scripts/analyzers/` in your Git checkout.
Set the project name, choose the source roots, track the files in Git and
adapt the tool settings and any build operations to your project. Keep the
`analyzers` list in sync with the tool directories. Inspect the selection
before launching a scan.

```sh
osa-k project validate
osa-k policy files
osa-k policy show --format json
osa-k run all
```

## Select the configuration

`--root PATH` identifies the Git checkout, defaulting to the current directory.
OSA-K resolves `--config-dir DIR` once against the Git root. The default is
`scripts/analyzers`. An absolute directory can be shared across checkouts.
Every enabled tool must have its configuration in the selected directory.
A missing directory, manifest or requested tool fails without searching elsewhere.

```sh
osa-k run all --root /work/library --config-dir scripts/osa-k
osa-k project validate --root /work/library --config-dir scripts/osa-k --check-ops
osa-k policy show csa --root /work/library --config-dir /opt/library-settings
```

These commands and `project compile-commands` accept `--project NAME`
to verify the name in the manifest. For automation, discover enabled
analyzers and build targets through [the project CLI](PROJECT_CLI.md).
CI can clone OSA-K alongside the project and run the executable from that clone.
Use trusted code and inputs for operations and compiler probes.

For each automated run, pass a fresh path under the job workspace to `--run-dir`.
Retain that entire directory, including [the index and evidence](REPORTS.md#machine-readable-results),
on both success and failure. A shared export lives inside the invocation.

## Describe the checkout

The [JSON Schema](../schemas/project.schema.json) describes the named v1
format for editors. The CLI additionally checks paths, model references,
operation declarations and driver-specific rules. JSON field names are
strict and duplicate keys fail validation.

| Field | Meaning |
| --- | --- |
| `version`, `name` | Use `1` and a lowercase identifier such as `example-library`. |
| `analyzers` | Required nonempty list of enabled analyzers. Every entry requires a configuration and extra configurations fail discovery. |
| `targets` | Map from compilation target names to `kernel` or `userspace`. Required for `compile_commands` and [Cppcheck](#supply-compiler-context). |
| `scopes` | Map each scope name to a nonempty list of repository-relative directories. Use `.` for the whole tree. |
| `source_groups` | Map names to repository-relative file patterns for [required coverage](#enable-tools). |
| `coverage_sets` | Name the groups each kind of full scan must cover. Declare together with `source_groups`. |
| `source_suffixes` | A nonempty subset of `.c` and `.h`. Both are selected by default. |
| `exclude_files` | Optional list of repository-relative `glob` patterns, each with a `reason`. |
| `exclude_directories` | Optional list of directory exclusions. Give each a `reason` and exactly one of `path` or `glob`. |
| `extra_exclusions_env` | Optional name of a variable listing literal directories separated by whitespace. Values containing `*` or `?` are invalid, even if normalization would remove them. Disabled by default. |
| `modules` | Ordered nonempty list of distinct [Kbuild directories](PROJECT_OPS.md#kbuild_check). Defaults to `["."]`. |
| `diagnostic_dependencies` | Optional directories with reviewed reasons for dependency-only Cppcheck diagnostics. |
| `clang_includes` | Ordered [Clang headers](ANALYZERS.md#project-clang-headers) for selected targets and source directories, applied after command selection. |
| `checker_includes` | Optional ordered [checker headers](ANALYZERS.md#project-checker-headers) shared by Sparse and Smatch. Each entry can restrict its use with `source_dirs`. |
| `requirements` | Optional [project dependencies](#declare-project-dependencies) for selected checks. |
| `build_variables` | Optional list of environment variable names to record in reports. Only list values suitable for publication in logs. |
| `ops` | Optional [ProjectOps registration](PROJECT_OPS.md). The manifest version also covers its commands. |

Source, model and include paths in these files are relative to the Git root.
The same rule applies to command arguments and explicit source selectors.
Moving the configuration leaves the project root unchanged.

## Select sources

Use an existing project directory for each active source root. An unresolved
root, a file in place of a directory or a symlink fails validation. Use an
existing parent for sources generated during a build. Planning a single
analyzer checks its roots. Project validation checks all enabled analyzers.
Report creation protects missing roots across all scopes declared in
`project.json`, including scopes outside the current selection. Shared
directory exclusions still apply. Both `run` and `replay` check their
destination before creating it, even when a check has an invalid scope or
file selector. A shared parent is allowed. For example, writing reports to
`out/reports` does not create a missing source root at `out/generated`.

For file selectors, both the requested path and the resolved file must
be eligible inputs. Keep dependency trees available to compilers. For
example, a project may own `vendor/adapter/` while importing headers
from the rest of `vendor/`. Select `vendor/adapter` as a source root and
declare the parent in the manifest.

```json
{
  "diagnostic_dependencies": [
    {"directory": "vendor", "reason": "The upstream driver supplies these declarations."}
  ]
}
```

A Cppcheck finding qualifies only when every native location belongs to
an excluded path or to a declared dependency outside the selected sources.
A single location in `vendor/adapter/` keeps the diagnostic active. Diagnostics
without locations, missing includes and analysis failures have separate checks.
The declaration does not remove any build input.

A directory `path` is literal and anchored at the project root.
The only recursive directory syntax is `**/` followed by a literal path.
For example, `{"path": "vendor"}` matches only the top-level directory.
`{"glob": "**/vendor"}` also matches `src/vendor`. Both forms exclude
the whole subtree. Use complete rules with a reason in the manifest.

```json
{
  "exclude_directories": [
    {"path": "third_party", "reason": "Imported dependency."},
    {"glob": "**/generated", "reason": "Generated by the build."},
    {"path": "lib/optional", "submodule": true, "unless_env": "CHECK_LIB=1",
     "reason": "Check the library separately by default."}
  ]
}
```

By default exclusions are unconditional and refer to ordinary directories.
Use `unless_env` for an exact `VARIABLE=value` opt-in. A `submodule` needs
a literal path. An excluded root may be absent. Initialize the submodule
before opting in. File patterns in `exclude_files` apply to the entire
project-relative file name and may cross directory boundaries.

Use project variables for `unless_env` and `extra_exclusions_env`. OSA-K
reserves `BUILD_JOBS`, `V`, `OSA_K_DIR` and `PYTHONDONTWRITEBYTECODE` for
worker processes. Source selection cannot depend on these variables.
Workers verify the effective exclusions against the plan before analysis.

## Declare project dependencies

Declare only prerequisites specific to the project. OSA-K already knows the
dependencies of each native analyzer. For example, a project can include
these entries in its manifest.

```json
{
  "requirements": [
    {"analyzers": ["sparse", "smatch"], "executable": "make"},
    {
      "analyzers": ["cppcheck", "csa", "clang-tidy"],
      "targets": ["us"],
      "source_roots": ["tests"],
      "header": "vendor/test.h"
    }
  ]
}
```

Use names from the configured analyzer and target lists. An executable
is a program name on the worker's `PATH`. When the project supplies a build
context for the selected operation, the probe defers the lookup until the
run can apply the project's environment. A header names an angle include. Optional `source_roots` restricts
it to selected compiler actions under the named project directories
(default `.`). The requirement applies independently to each matching action,
even when one source has several commands. The database must identify the
compiler directly. OSA-K queries its ordered include search path with
empty preprocessing input in the command directory, before adding analyzer
models or include paths. This verifies presence only.
Compilation and transitive dependencies remain subject to the actual run.

`project validate` checks the declaration statically. `project probe` checks
the selected requirements and reports those awaiting a database as deferred.
`run` enforces them again. A header requirement does not authorize any
diagnostic suppression. See the [Cppcheck policy](ANALYZERS.md#cppcheck)
for omitted system headers and the resulting [coverage limits](COVERAGE.md#cppcheck).

## Enable tools

Add one `<tool>/config.json` per enabled tool in the configuration directory.
Each file selects a `scope`, describes `coverage` and supplies the
[driver's fields](../osa_k/registry.py). A tool cannot override shared
exclusions or specify its own `source_roots`. Both `policy validate` and
`run all` use the configured subset in registry order. Selecting a missing
tool explicitly fails. Missing, duplicate and undeclared analyzers fail
before any build starts.

An analyzer can require coverage of particular parts of a full scan.
Define groups once in `project.json` using lowercase identifiers.

```json
{
  "source_groups": {
    "driver": ["src/core/*.c"],
    "tests": ["**/kunit/**/*.c", "tests/unit/*.c"]
  },
  "coverage_sets": {
    "sources": ["driver", "tests"],
    "module": ["driver"]
  }
}
```

In each analyzer's `config.json`, choose a set independently of its source scope.

```json
{"coverage_set": "sources"}
```

A project can omit both maps if it has no group requirements. With sets
declared, each analyzer must select one. Unknown and repeated names fail
validation. Groups never add inputs or override source exclusions.
Each group needs at least one completed
project-relative path matching one whole-path glob. A missing group makes
the scan incomplete, even if the build succeeded. File, revision, rule,
scope and profile selections do not imply full coverage. The offline
verifier checks the same groups against the saved inventory. The resolved
policy stores `required_coverage` as a map from selected names to patterns,
so it can be checked without the project checkout.

Projects choose their [analyzer settings](ANALYZERS.md) explicitly.
Checkpatch requires `strict` and `max_line_length`. Omit `version_comparisons`
when no version comparison needs an exception.
Coccinelle requires the decision on rules without report mode.
Supply the complete requested checker lists for CSA and clang-tidy.
Cppcheck requires the categories, analysis level and inconclusive mode.
Optional fields such as external diagnostics and clang-tidy options
can be omitted when empty. Use
`policy show --format json` to see the expanded settings. Use
[build expectations](PROJECT_OPS.md#required-build-sources) to detect loss
of a particular file within a group for the selected build configuration.

Use the [per-tool JSON Schemas](../schemas/) for editor validation. For example
`schemas/cppcheck.schema.json` describes `cppcheck/config.json` before OSA-K
merges in the shared settings. Always run `project validate` for references
between files and other semantic checks.

| Tool | Additional inputs |
| --- | --- |
| Checkpatch | [Checkpatch options](../examples/source/scripts/analyzers/checkpatch/config.json) and the [bundled executable](CHECKPATCH.md). |
| Coccinelle | [Reporting options](../examples/source/scripts/analyzers/coccicheck/config.json) and a rule tree or selected rule. Register `macros` and `iterators` independently as needed. |
| CSA | [Checker families and external diagnostics](../examples/compiled/scripts/analyzers/csa/config.json). Models can identify project headers that supply contracts. |
| clang-tidy | [Checks and project API lists](ANALYZERS.md#clang-tidy) and [compiler warning exceptions](ANALYZERS.md#compiler-warning-exceptions). |
| Cppcheck | Each [profile](../examples/compiled/scripts/analyzers/cppcheck/config.json) requires `name`, a nonempty `roots` list and a `build` object with a `target` and nonempty `libraries`. Library or forced-include references resolve named models. |
| Sparse | [Module scope](../examples/kbuild/scripts/analyzers/sparse/config.json) and `kbuild_check`. |
| Smatch | [Module scope](../examples/kbuild/scripts/analyzers/smatch/config.json), `kbuild_check` and installed model data. The project can extend individual models. |

Models use a project-relative `path` and a `reason`. Supply a unique
`name` when a tool references the model by name. Run `osa-k policy validate`
after editing any model or scope.

## Add a build when needed

Source checks need no project Python. For compilation database consumers
either supply a [database and manifest](PROJECT_CLI.md#share-one-export-across-jobs)
or implement `compile_commands` as in
the [library example](../examples/compiled/scripts/analyzers/project_ops.py).
For Sparse and Smatch provide a [Kbuild operation](../examples/kbuild/scripts/analyzers/project.json)
that runs the real module build with the supplied checker. Export the selected
kernel build directory as `KERNEL_BUILD` in [the build context](PROJECT_OPS.md#build_context).
Include `KERNEL_BUILD` in `build_variables` to record the path in `run.json`.

Projects with suitable build targets can [register commands](PROJECT_OPS.md#register-build-commands)
directly in `project.json`. A project can keep Python for individual operations
that need custom logic. Check command executable availability with
`osa-k project validate --check-ops`. See [ProjectOps](PROJECT_OPS.md)
for the interface, [compiler command reuse](ANALYZERS.md#share-compiler-commands)
for export frequency and [coverage](COVERAGE.md) for evidence of completed work.

## Supply compiler context

A profile selects source files and analyzer settings. A compilation target
identifies the build that supplies their commands. Multiple profiles may
share a target. The [library example](../examples/compiled/scripts/analyzers/project.json)
declares `"targets": {"library": "userspace"}` and its `core` profile selects
`"target": "library"` inside `build`. It needs no kernel module or Kbuild.

Declare `targets` in `project.json` for every exporter. For Cppcheck,
set `build.target` on each profile, including when you supply an existing compilation database.
Use distinct names for profiles. Both profile and target names must match
`[a-z][a-z0-9_-]*`. Reserve the target `all` for the combined export. Target names
are independent of `scopes`, which describe source directories. The target
kind controls header handling and checks for missing compilation commands.

The [Cppcheck schema](../schemas/cppcheck.schema.json) allows these omissions.

| Location | Default |
| --- | --- |
| Policy | Empty `advisories`, `callback_patterns` and `omitted_system_headers`. Disabled `unmatched_inline_advice` keeps unmatched suppressions blocking. |
| Profile | Empty `shared_headers`. |
| Profile build | Empty `include_dirs`, `undefines` and `source_macros`. No forced include. |

Omit the whole optional field to use its default. Unknown keys, nulls and
partial objects fail validation. List the requested checks in `enabled`,
including `unusedFunction` when appropriate for a [full profile](ANALYZERS.md#cppcheck).
The saved `policy.json` includes the requested categories in `configured_policy`
and resolved build settings in `tool_setup.profiles`.

Group directories belonging to one program into a single Cppcheck
profile. This keeps whole-program checks together across its source roots.

```json
{
  "name": "daemon",
  "roots": ["tools/main", "tools/helpers"],
  "shared_headers": ["include"],
  "build": {"target": "programs", "libraries": ["gnu", "posix"]}
}
```

When two builds compile the same sources, give each build its own target
and assign [every command](PROJECT_OPS.md#compile_commands)
to one target. Cppcheck profiles for different targets can share a root.
Within one target, roots must be disjoint so each command belongs to at
most one profile. Each profile uses only commands matching its
`build.target` and source selection.

The optional Cppcheck field `build.source_inventory` defines which source
paths must appear in that target's commands.

| Value | Expected inputs |
| --- | --- |
| `tracked` | Every eligible tracked C file in the profile. This is the userspace default. |
| `target` | Only the active build inputs. This is the kernel default. See the [compilation inventory](COVERAGE.md#compiler-actions-and-source-paths) for omitted paths. |

A `target` profile can consist entirely of generated C files, including
files ignored by Git. Declare the containing directory in `roots` and
include every generated compiler action in the export. An empty database
or a full profile with no selected commands fails the check.

For a userspace target with inactive sources, choose `target` and use a
ProjectOps export or its saved manifest. A bare userspace database cannot
justify those omissions. An explicit C file must have a command in the
requested profile. Without `--profile`, OSA-K checks all matching profiles.
It can skip a `target` profile missing the file only when verified exports
both establish that absence and supply a command in a different target.
Missing commands in a `tracked` profile always fail. See the
[mixed build example](../examples/README.md#mixed-builds).

Each profile root and shared header directory must lie in the configured
source scope. Write normalized repository-relative paths in configuration.
For CLI file selection, use a project-relative path or an absolute path
inside the project. A header can select several profiles.
An explicit profile must own the requested input or share that header.

Name the compiler directly and include each program's real include
directories, preprocessor flags, target flags and dialect. If the build
uses response files (`@file`), expand them or fail the export explicitly.
Only [ProjectOps actions](PROJECT_OPS.md#compile_commands) may include
bare launcher prefixes. Supplied databases must contain direct commands.
OSA-K checks the executable field of every entry before target selection.
Keep generated headers available while the drivers run. Build dependencies
belong to the project.

`--compile-commands FILE` supplies one database for every selected profile.
Also pass `--compile-manifest FILE` for multiple targets or a full scan
with [required build sources](PROJECT_OPS.md#required-build-sources).
Relative paths start in the caller's working directory. Supply both files
on the command line for a shared external export. Otherwise OSA-K requests
one export. Active profiles that use different targets share an `all`
export. Missing operations and invalid inputs fail the check.

Use `build.include_dirs` for additional include directories. To load a
model conditionally, register it in `models` and set
`"forced_include": {"model": "api", "when_exists": "src/api.h"}` in the
profile's `build` object. OSA-K validates the named model and passes it
to Cppcheck only when the project-relative file exists. Omit
`forced_include` when the profile needs no model header. Neither setting
can supply a missing compiler command.
