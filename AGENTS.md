# Working on OSA-K

OSA-K runs static analyzers on C projects and Linux kernel modules.
The project under analysis owns its build commands, source layout,
dependencies, policies and models. Keep OSA-K independent of any one
project. Use the [integration guide](doc/PROJECT_INTEGRATION.md) when
the change belongs in project configuration.

## Before reviewing or editing

Read the applicable `AGENTS.md` files from the repository root through
the target directory, even when starting work from the root. Follow
the more specific instructions for each affected subtree.

- [Analyzer drivers](osa_k/analyzers/AGENTS.md)
- [Reporting and offline verification](osa_k/reporting/AGENTS.md)
- [Tests and fixtures](tests/AGENTS.md)
- [Checkpatch ownership and review](doc/CHECKPATCH.md#ownership-and-review)
  applies to the imported snapshot, the optional interface and the driver.

Start at the [documentation map](README.md#documentation) and read the
guides for the affected commands. Keep new or moved guides reachable
from that map. Review [trusted inputs](SECURITY.md) before executing
project commands or sharing reports.

## Where to make changes

- [CLI](osa_k/cli.py) and [arguments](osa_k/arguments.py) define public
  commands and selections. [Project discovery](osa_k/project.py) resolves
  the checkout and configuration directory.
- [Integration](osa_k/integration/) handles source scope and project
  operations. [Policy](osa_k/policy/) resolves configuration and models.
  [Compilation](osa_k/compilation/) handles exports and command identity.
- [Execution](osa_k/execution/) plans work and coordinates workers.
  [Runtime](osa_k/runtime/) manages processes and their environment.
  Follow [one check](doc/ARCHITECTURE.md#follow-one-check) across packages.

## Change and check the contract

Write documentation, comments and commit messages in English. Use an
imperative commit subject with an area prefix. Keep CLI help, producers,
readers, [schemas](schemas/), [examples](examples/README.md) and tests
consistent. Follow the [schema instructions](CONTRIBUTING.md#change-a-configuration-format)
for generated policy files.

Use `./osa-k` from the checkout being changed. For `setup` tests use a
temporary `HOME` so the user's installed link stays intact.

- `make lint` runs Ruff.
- `./osa-k self-test --probe` checks the test environment.
- `./osa-k self-test` runs the [checkout suite](CONTRIBUTING.md#check-the-driver-checkout).

Report what ran and distinguish a skipped or incomplete check from a pass.

## Review guidelines

Compare Checkpatch behavior with the pristine script at the pinned Linux
revision. Leave defects shared with Linux upstream. Do not request local
fixes for them. Report changes in native behavior or defects in how OSA-K
invokes the script, validates coverage or applies policy.

Prioritize false clean results, lost diagnostics and mismatched evidence.
For changes to selection or exceptions, trace one included and one
excluded input through the driver and offline verifier. Check repeated
compiler actions separately. Treat missing results and unverified
coverage as incomplete.

Keep project-specific build details and private paths out of the kit,
examples and test fixtures. Report each finding with its location,
the triggering input and the observable effect.
