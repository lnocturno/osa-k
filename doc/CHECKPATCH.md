# Linux Checkpatch in OSA-K

One OSA-K commit provides everything needed to run Checkpatch offline
with Git, diffutils and Perl including `JSON::PP`.

- [SOURCE](../vendor/checkpatch/SOURCE) identifies the Linux revision and hashes of the five
  unmodified files under [linux/](../vendor/checkpatch/linux/). Keep the upstream paths so
  Checkpatch can find its dictionaries and documentation.
- [patches/](../vendor/checkpatch/patches/) contains a small, ordered series against Linux.
  [update.py](../vendor/checkpatch/update.py) applies it to a temporary copy and writes
  `linux/scripts/checkpatch-json.pl`. Commit the generated executable
  so read-only consumers can run it directly. Never edit either script by hand.
- The [driver](../osa_k/analyzers/checkpatch/) selects inputs, supplies
  native options, validates completion, matches exceptions and produces
  reports. Projects own their scopes, disabled categories and exceptions.

## Ownership and review

Linux owns input parsing, file handling, checks and native verdicts.
Import upstream fixes only by updating the snapshot. Never carry fixes
to native behavior in the local patch series, even temporarily.

Limit local patches to an optional interface for observing Checkpatch.
With the same inputs and options, the bundled executable must preserve
the original diagnostics, console output and exit status. Compare it
with the unmodified script at the recorded revision. Propose generally
useful interfaces such as JSON Lines to Linux and drop the local patch
when the imported revision provides the interface.

Keep selection, execution, evidence validation and exception matching in
the OSA-K driver. A completion describes what Linux processed. Reject
missing or inconsistent evidence as incomplete. Never synthesize a
completion, reproduce a Linux check in the driver or add project policy
to the Perl series.

## Update on demand

When a new Linux check or fix is needed, prepare a reviewable update
from a trusted local checkout of [Linux](https://github.com/torvalds/linux).
For example, after fetching and verifying a final release tag there,
run from the kit root

```sh
python3 vendor/checkpatch/update.py --linux /path/to/linux v7.5
python3 vendor/checkpatch/update.py --check
git diff --stat -- vendor/checkpatch
python3 -m unittest tests.integration.analyzers.checkpatch.test_bundle
make lint
./osa-k self-test
```

The importer reads Git blobs at the tag or a full commit ID. It ignores
worktree edits. The initial snapshot uses a post-v7.4 commit because v7.4
lacks `scripts/type_macros.checkpatch`. Missing inputs or a patch conflict
stop the import before writing files. Review changes in diagnostics and
coverage on consuming projects before landing the update. Keep policy
decisions in separate project changes.

For a patch-only change, edit the series and run
`python3 vendor/checkpatch/update.py --rebuild`. The offline `--check`
verifies the manifest, reapplies the series in filename order and compares
the executable byte for byte. The [weekly job](../.github/workflows/upstream.yml)
also tries Linux master in a disposable checkout. Its local commit is
discarded with the runner. Only an explicit maintainer update changes
the snapshot used by ordinary CI and consumers.

## Native interface

`--jsonl=FILE` adds a UTF-8 stream alongside ordinary Checkpatch output.
Each input opens with an `input` record containing its argument `name`.
Each accepted `diagnostic` has the native `severity`, `type` and `message`,
including any quoted patch lines and location. A `complete` record closes
the input with `errors`, `warnings`, `checks` and `lines`. Repeated names
have separate records. The driver requires ordered inputs, consistent
counts and a matching exit status. It preserves the raw stream for audit.

If an input name or diagnostic message contains invalid UTF-8, the
event carries the original bytes as lowercase hexadecimal in `name_hex`
or `message_hex` in place of the text field. The reader restores the
bytes before matching source context. The human-readable summary may
show replacement characters. The native and effective logs retain the
original bytes.
