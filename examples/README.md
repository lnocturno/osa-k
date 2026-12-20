# Try an OSA-K project

Each directory is a complete project. Choose the example that matches the
inputs your analyzers need. Install its [native tools](../doc/INSTALLATION.md#requirements-by-task) first.

| Example | Analyzers | Project operations |
| --- | --- | --- |
| [source](source/) | Checkpatch and Coccinelle | None |
| [compiled](compiled/) | CSA, clang-tidy and Cppcheck | [Build context and compiler commands](compiled/scripts/analyzers/project_ops.py) |
| [mixed](mixed/) | CSA, clang-tidy and Cppcheck | [Make recipes for two targets](mixed/scripts/analyzers/export.py) |
| [kbuild](kbuild/) | Sparse and Smatch | [External module check](kbuild/scripts/analyzers/project.json) |

## Run an example

Run these commands from the OSA-K checkout. Set `example` to `source`,
`compiled`, `mixed` or `kbuild`. Use a temporary Git repository because OSA-K selects
tracked files from the Git root and writes reports in that project.

```sh
example=source
sample=$(mktemp -d)
cp -R "examples/$example/." "$sample/"
git -C "$sample" init -q
git -C "$sample" add .
./osa-k project validate --root "$sample" --check-ops
./osa-k project plan --root "$sample" --format json
./osa-k policy files --root "$sample"
unset cocci
if [ "$example" = source ]; then
    COCCINELLE_DIR="$sample/rules" ./osa-k run all --root "$sample"
else
    ./osa-k run all --root "$sample"
fi
```

The example inputs should produce a clean result for each enabled analyzer.
Read the printed report paths and check `coverage` in each
[`run.json`](../doc/REPORTS.md#machine-readable-results). Change files in
the temporary directory to see how findings affect the exit status.

## Source files

The [source manifest](source/scripts/analyzers/project.json) selects C files
under `src/`. Install Perl, the Linux Checkpatch scripts and `spatch` with
Python support. The command above selects the [included rule](source/rules/self_compare.cocci)
so the example works independently of the installed kernel rule set.

In the copy of [limits.c](source/src/limits.c), replace `count < 0` with
`count == count`. Run the following command and expect one finding and exit 1.

```sh
COCCINELLE_DIR="$sample/rules" ./osa-k run coccicheck --root "$sample"
```

## Compilation database

The [library manifest](compiled/scripts/analyzers/project.json) defines one
userspace target. Install a C compiler, Clang, clang-tidy, PyYAML with LibYAML
and Cppcheck. The example exports the complete command for
[library.c](compiled/src/library.c). With `run all`, each of the three run records
shows `compilation.origin` as `shared`. The invocation has one
`compilation/export.json` listing the consumers.

In a real project obtain the commands from the build
system to capture generated headers, include paths, macros and compiler flags.

To run independent jobs, reuse the temporary project created above with
`example=compiled`. Export once and pass the database and manifest to all three consumers.

```sh
set -e
db="$sample/compile_commands.json"
./osa-k project validate --root "$sample" --format json
./osa-k project compile-commands --root "$sample" --output "$db" --format json > "$sample/export.json"
for tool in csa clang-tidy cppcheck
do
    ./osa-k run "$tool" --root "$sample" --compile-commands "$db" --compile-manifest "$sample/export.json"
done
```

The [export result](../doc/PROJECT_CLI.md#export-a-database) should report
one userspace command. Each new run records `compilation.origin` as `supplied`.

## Mixed builds

Use the compiled example's dependencies plus GNU Make. Run the initial
commands with `example=mixed`. The [manifest](mixed/scripts/analyzers/project.json)
uses `ops.commands` to invoke a [small exporter](mixed/scripts/analyzers/export.py).
It checks the output of `make -Bn` against an independent object inventory.
The [Makefile](mixed/Makefile) simulates kernel and userspace compilation
with different macros. No kernel tree is required. All three analyzers
require the project's `shared` source group in a full scan. The group
checks the presence of the source. The export independently accounts
for each compilation of that source.

The [project declaration](mixed/scripts/analyzers/project.json) gives
CSA and clang-tidy a [kernel model](mixed/scripts/analyzers/kernel.h) only
for `ks`. The two Clang drivers replace `-nostdinc` with `-nostdlibinc`
on these actions to read their own `stddef.h`. The original Make recipes,
the shared export and Cppcheck remain independent of Clang. Compare the
`original`, `added` and `command` fields of the native input records for
`src/shared.c` across targets.

The `driver` and `app` profiles share `src/`. The `ks` target builds
`shared.c` once. The `us` target builds it twice with different flags.
`run all` shares one export with six commands. Each analyzer should complete
five commands for three distinct paths. Policy excludes one command for
`vendor.c`. The tracked `inactive.c` has no command in either target.
Inspect [compiler action coverage](../doc/COVERAGE.md#compiler-actions-and-source-paths)
in each report.

To check one profile offline, export just `us` and save both the manifest
and invocation. Use the same verifier after transferring them.

```sh
set -e
job=$(mktemp -d)
scope=us
./osa-k project compile-commands --root "$sample" --scope "$scope" \
    --output "$job/commands.json" --format json > "$job/export.json"
./osa-k run cppcheck --root "$sample" --profile app --require-coverage \
    --compile-commands "$job/commands.json" --compile-manifest "$job/export.json" \
    --run-dir "$job/run"
./osa-k project verify-commands --project example-mixed --scope "$scope" \
    --compile-commands "$job/commands.json" --compile-manifest "$job/export.json"
./osa-k report verify --run "$job/run" --require-profile app --compile-manifest "$job/export.json"
./osa-k report pack --run "$job/run" --output "$job/run.tar.zst"
./osa-k report findings --run "$job/run.tar.zst" --grouped
```

Set `scope=all` to export and verify both targets together.
Either database supplies the same three selected `app` actions.
For CSA and clang-tidy use `--scope us` on the run and `--require-scope us`
on verification. An unrestricted job should use `--require-full` instead.

## Kbuild

The [module manifest](kbuild/scripts/analyzers/project.json) selects
[src/](kbuild/src/) as the external module directory. Install GNU Make,
a kernel build toolchain, a prepared kernel build tree, Sparse and Smatch
with its data files. Use a temporary path without spaces for Kbuild.
The example's [build context](kbuild/scripts/analyzers/project_ops.py)
defaults to `/lib/modules/$(uname -r)/build`. Set `KERNEL_BUILD` to an
absolute path to use another tree. Both checker probes and Make use that
directory. Verify the selected path in `run.json` under `configuration`.

The manifest registers a [Make target](kbuild/Makefile) for `kbuild_check`
and a shared build lock. OSA-K passes the checker command, captures output
and propagates the build status. The sample needs no
[checker headers](../doc/ANALYZERS.md#project-checker-headers).

Each checker runs a separate `C=2` build of [sample.c](kbuild/src/sample.c).
Both build logs should show a `CHECK` step, even when the second build reuses
the first build's object file. The example leaves build products in the copy
of `src/`. The example ignores its Kbuild outputs and lock so a second
checker can use the same clean Git checkout. It never installs or loads
the module.
