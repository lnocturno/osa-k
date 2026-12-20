# Install OSA-K and select the tools

Run `./osa-k` from the checkout on Linux with Python 3.14 or newer as
`python3`. OSA-K uses the standard library's optional `compression.zstd`
module for reports. Check your Python build with
`python3 -c 'import compression.zstd'`. If the import fails, use a Python
build with Zstandard support.

For project analysis, install Git and use a Git checkout of
the project. The [quick start](../README.md#quick-start) uses only `cc`
and Clang in addition to these prerequisites.

To run `osa-k` from another directory, use the absolute path to the
launcher or link it into your user account.

```sh
./osa-k setup
export PATH="$HOME/.local/bin:$PATH"
osa-k --help
```

Keep the checkout in place. `setup` creates `~/.local/bin/osa-k` and
refuses to replace a different installation. It leaves shell startup
files and the native tools alone.

## Requirements by task

Choose the rows that apply to your project. Individual tools can have
additional requirements from the project's build and policy.

| Task | What you need |
| --- | --- |
| [Read and verify a saved invocation](REPORTS.md) | The kit and Python. Offline readers work without the original project checkout or analyzer executables. |
| [Validate configuration and plan a run](PROJECT_CLI.md) | Git, the project checkout and its configuration. `--check-ops` also checks operation executables. |
| [Checkpatch](ANALYZERS.md#checkpatch) | Perl and the Linux Checkpatch scripts. Fetching a snapshot uses curl with `--parallel` and `--retry-all-errors`. Git provides a second way to resolve `master` if the GitHub API is unavailable. |
| [Coccinelle](ANALYZERS.md#coccinelle) | `spatch` with Python support, builtins, semantic patches and access to `pidfd_open`. Versioned rules use GNU `sort`. Iterator models can require `cpp`. |
| [Clang Static Analyzer](ANALYZERS.md#clang-static-analyzer) | Clang, project headers and a compilation database. |
| [clang-tidy](ANALYZERS.md#clang-tidy) | clang-tidy, PyYAML with LibYAML, project headers and a compilation database. |
| [Cppcheck](ANALYZERS.md#cppcheck) | Cppcheck 2.22 or newer, the build compiler, project dependencies and a compilation database. |
| [Sparse and Smatch](ANALYZERS.md#kbuild-checks) | The selected checker, a prepared kernel tree and the project's Kbuild operation. Smatch also needs its data files. |
| [Run the checkout tests](../CONTRIBUTING.md#check-the-driver-checkout) | Use `./osa-k self-test --probe` for the test suite's full dependency list. |

From the configured project, check one analyzer before running it.

```sh
osa-k project probe --analyzer csa --format json
```

The [probe](PROJECT_CLI.md#probe-selected-analyzers) can report deferred
checks that need build context. It never builds the project. OSA-K can
[obtain compiler commands](PROJECT_OPS.md) during a run or accept a
[supplied database](PROJECT_CLI.md#share-one-export-across-jobs).

## Maintain the native tools on Fedora

Install Clang and clang-tidy separately if your project uses them.
Use the account that will run the tools. You can copy
[`osa_k/installer.py`](../osa_k/installer.py) alone to a Fedora host and run
`python3 installer.py status --details` or `python3 installer.py install`.
Only DNF needs sudo. From the checkout, the same operations are available through the CLI.

```sh
./osa-k status --details
./osa-k check-updates
./osa-k install
./osa-k rebuild --jobs 4
```

`install` installs dependencies and updates tools. It builds Smatch,
Bart Van Assche's Sparse and Coccinelle from their upstream master branches,
requests Cppcheck 2.22 or newer from Fedora and selects Checkpatch
from the running kernel's installed tree. If the enabled repositories cannot
supply this version, DNF stops the installation. The installer skips
source builds already at the current revision.
`rebuild` forces fresh builds. `check-updates` can refresh DNF metadata.

The installer stores builds, logs and active links under
`~/.local/share/osa-k`. It leaves shell startup files alone.
For direct use in the current shell, run

```sh
export PATH="$HOME/.local/share/osa-k/bin:$PATH"
```
