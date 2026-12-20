# Trusted inputs and report contents

Use OSA-K with projects and tools you trust. ProjectOps can execute the
commands in the project configuration. A build may also run generated code.
An external compilation database can name executables and supply compiler
flags. A probe with a database can run those compilers. OSA-K provides no
sandbox for these operations.

Read the manifest, tool configuration and build commands first. Use
`project validate` and `project plan` for static inspection without executing
project commands. Isolate unfamiliar inputs from credentials, private
checkouts and writable host directories.

## Sharing a report

A report can contain source excerpts, full paths, compiler arguments,
environment values, build logs, tool versions, Git revisions and exception
reasons. A packed archive also retains native logs and intermediate evidence.
Checksums detect inconsistencies within the supplied evidence. They cannot
establish who produced it.

Keep original reports in a restricted location. To share a problem publicly,
reproduce it in a small standalone project, inspect the output and share
only the necessary files. Editing a verified report invalidates its evidence.
Review any configured `build_variables` before recording a run.

## Reporting a security issue

Use the repository's private vulnerability reporting option when available.
If no private channel is listed, ask a maintainer for one without posting
sensitive details. Include the OSA-K revision, tool versions, observed
behavior and a minimal reproducer that you can share privately. Keep
original project files, credentials and full report archives out of public
issues and pull requests.
