# Exceptions in project sources

Run [policy inspection](AUDIT.md#inspect-policy-and-exceptions) for the
selected project. Pass the same `--root` and `--config-dir` as for the check.

Source positions count physical lines. A form feed or a vertical tab
inside a line cannot move a suppression onto the following statement.

## Choose the smallest justified scope

First classify the finding: a real defect or style violation, an intentional local
convention, a missing analyzer model, or a tool limitation. Fix real defects and
ordinary style violations. For a false positive, identify the invariant or API
contract that makes the code valid before choosing an exception.

| Situation | Preferred location | Scope and tradeoff |
| --- | --- | --- |
| One declaration, statement or call has a local reason | Source comment for one exact rule | Keeps the explanation beside the code and leaves neighboring findings active. |
| One macro intentionally expands to declarations, initializer entries or tokens | Macro comment | Covers that construct; Checkpatch and Cppcheck have different macro matching behavior in the source comment reference. |
| A table or related group needs a consistent local layout | Paired block comments | Bound the exception tightly and close it immediately after the affected construct. |
| A whole file follows an external naming or layout contract | File comment for one exact rule | Use only when the reason applies throughout the file, including future additions. |
| The analyzer lacks a shared API contract | Analyzer model or native annotations | Teach allocation, ownership, control flow or macro semantics once; retain checks at callers. |
| A recurring project convention has a recognizable form | A narrow rule in the analyzer's JSON policy | Match the rule and relevant file/source structure; retain original diagnostics where supported. |
| A diagnostic category is intentionally inapplicable throughout the project | Native category selection through policy | Broadest diagnostic exception: future occurrences of that category are also disabled. |
| Generated or independently maintained sources are outside the tool's remit | Source exclusions in policy | Removes analysis coverage, rather than just one diagnostic; do not use it to hide a local warning. |

State *why the code is valid* in the reason: for example, "Expands to initializer
entries, not a statement" or "Keep the kernel reference-release callback ABI."
"False positive" or "Make CI pass" alone does not explain the contract. Prefer a
model for a shared semantic limitation over repeated suppressions at every caller.
Models are partial contracts and need their own regression evidence; they do not
prove runtime behavior.

Do not broaden an exception solely because another occurrence appears. Recheck the
reason when moving code, changing a macro, updating a tool or removing a caller.
Keep unrelated fixes and exception-policy changes separately reviewable.

[Audit a saved run](AUDIT.md#audit-a-saved-run) to see which declarations
matched and compare two reports. Native suppressions can hide a diagnostic
before the driver sees it. Their hit counts remain unknown.

## Checkpatch

Checkpatch has three distinct diagnostic layers in this repository:

| Layer | Where to edit | What appears in reports |
| --- | --- | --- |
| Local source exception | `checkpatch-suppress*` comments | Native finding remains in `checkpatch.out`; the effective report marks the match `EXEMPT`. |
| Recognized project layout | `macro_body_layouts`, `line_layouts`, `version_comparisons` or `logging_calls` in `checkpatch/config.json` | Native finding remains; only the matching rule and source form become `EXEMPT`. |
| Native category/option selection | `disabled_checks`, `strict`, `max_line_length` in the same policy | Disabled categories are not emitted, even in the raw log. Options affect which findings are produced. |

OSA-K generates a temporary `.checkpatch.conf` from policy, including native
`--ignore` for `disabled_checks`. Do not maintain another `.checkpatch.conf`, edit
the installed `checkpatch.pl`, or rely on ad hoc native flags for a shared exception.
OSA-K applies source-comment and layout exceptions to the native output.
The policy does not support arbitrary diagnostic text filters.

### Line, macro, block and file examples

Use a standalone comment with one exact uppercase rule ID and a [reason](#source-comment-reference).
The following examples illustrate syntax; the reason must hold for the actual code.

One code line (for example, a userspace signal-handler flag):

```c
/* checkpatch-suppress VOLATILE ; Read by the signal handler. */
static volatile sig_atomic_t stop_requested;
```

The unsuffixed form applies to the next code line, skipping blank lines and comments.
It covers one line of a statement or macro. For `PREFER_FALLTHROUGH` and
`TYPO_SPELLING`, it can cover the next complete comment. Checkpatch
can also report `PREFER_FALLTHROUGH` on its own annotation.

To cover one identifier regardless of Checkpatch's first-use location, put a
symbol declaration immediately before code using the identifier.

```c
/* checkpatch-suppress-symbol CAMELCASE symbolName=externalField ; Defined by the external ABI. */
unsigned int externalField;
```

This form requires `CAMELCASE`. Both the native message and verified
source quotation must name the exact symbol. Only declarations in the
source snapshot available to that invocation participate.

One complete macro definition, including continuation lines:

```c
/* checkpatch-suppress-macro COMPLEX_MACRO ; Expands to initializer entries. */
#define EXAMPLE_IDS \
	EXAMPLE_READ, \
	EXAMPLE_WRITE
```

Use `-macro` before `#define`, outside its replacement body. It covers the definition,
not every expansion at its call sites. `COMPLEX_MACRO` requires a macro target.
For generated functions, restrict any layout exception to the known macro
and its invocation shape. An ordinary prototype or an incomplete patch can
lack the source context needed to justify the exception.

A bounded group of declarations or table rows:

```c
/* checkpatch-suppress-begin LONG_LINE_COMMENT ; Preserve aligned field descriptions. */
struct example {
	u32 first;  /* Field descriptions are aligned across this structure. */
	u32 second; /* Keep the same layout for the related fields. */
};
/* checkpatch-suppress-end LONG_LINE_COMMENT */
```

Repeat the exact rule on `-end`; it needs no reason. The range starts at the first
code line after `-begin` and ends before `-end`. Other rules still apply inside it.
For a standalone comment diagram, the plain line marker skips comments; inspect
the narrowly matched `LONG_LINE_COMMENT` entries in `line_layouts` instead.

A file-wide exception, placed before all code and preprocessor directives,
including an include guard:

```c
/* checkpatch-suppress-file CAMELCASE ; Preserve external ABI names throughout this header. */
#ifndef _EXAMPLE_H_
#define _EXAMPLE_H_
struct example_abi {
	u32 externalField;
};
#endif
```

Use separate comments for different rules. Wildcards, trailing inline markers,
missing reasons, incomplete macro definitions and unclosed blocks are invalid.

### Shared layout policy

`macro_body_layouts` recognizes specific macro invocations and their first body
entry for `PARENTHESIS_ALIGNMENT`; it is distinct from a `-macro` comment on a
definition. For example, state-table rows use a reviewed indentation convention.
`line_layouts` matches `LONG_LINE` or `LONG_LINE_COMMENT` by rule, file glob and a
full match of the whitespace-normalized source line. This can cover aligned
state rows and diagrams. A single exceptional construct usually belongs in source;
a recurring convention can belong in policy. Neither mechanism mutes every warning
containing a macro name.

Version guards and log formats can use structured policies.

```json
{
  "version_comparisons": [{
    "codes": [{"name": "LINUX_VERSION_CODE", "constructor": "KERNEL_VERSION", "arity": 3}],
    "integers": ["VENDOR_RELEASE"],
    "reason": "Keep version identifiers on the left in backport guards."
  }],
  "logging_calls": [{
    "names": ["pr_info", "pr_warn"],
    "file_glob": "src/*.c",
    "reason": "Keep the searchable message on one line."
  }]
}
```

`CONSTANT_COMPARISON` requires a complete `#if` or `#elif` expression with
at least one declared comparison. Boolean combinations, `defined` guards
and continued lines are supported. `LONG_LINE_STRING` requires a listed
call whose prefix fits the limit and whose line ends with the first string
argument followed by a comma or the call terminator.

### Validate the source context

```sh
osa-k run checkpatch src/include/example.h
osa-k run checkpatch --base develop
osa-k run checkpatch --commits develop
```

File mode reads the selected file. Diff mode reads the current source alongside the
patch; commit mode reads each commit's source. A patch supplied through
`osa-k run checkpatch -` has only its hunk context: a missing file marker,
opening/closing block marker or macro continuation can prevent correct matching or
fail validation. Use file/diff/commit mode when the supplied patch lacks that context.
Diff mode omits commit messages; commit mode checks the selected commits separately.

## Source comment reference

Checkpatch, Cppcheck, Coccinelle and CSA use this standalone-comment convention:

```c
/* checkpatch-suppress RULE ; reason */
/* cppcheck-suppress ID ; reason */
/* coccinelle-suppress RULE ; reason */
/* csa-suppress CHECKER ; reason */
```

| Suffix | Scope |
| --- | --- |
| None | Next code line. |
| `-macro` | Complete following `#define` for Checkpatch/Coccinelle/CSA; expansions at use sites for Cppcheck. |
| `-begin` / `-end` | Enclosed range; repeat the same rule in the closing comment. |
| `-symbol` | One Checkpatch `CAMELCASE` identifier named by `symbolName`. |
| `-file` | Whole file; place before all code, including preprocessor directives. |

Each declaration names one exact diagnostic ID or rule, without wildcards. Opening
comments require a reason, either after `;` or in an immediately adjacent
standalone block, including a one-line block comment. A blank
line breaks the association. Closing comments require no reason. A single block can
explain consecutive standalone directives.

```c
/*
 * Preserve the public callback signature used by the dispatcher.
 */
/* checkpatch-suppress FUNCTION_ARGUMENTS */
void finish_request(struct request *, int);
```

Malformed declarations, incomplete macros and unclosed ranges fail. An exception for one analyzer has no
effect on the others.

- **Cppcheck:** matching is native; suppressed diagnostics are absent from its output.
  The inventory records declarations, not hit counts. `symbolName=NAME` may appear
  between the ID and reason. Repeat it on the matching `-end`. Frontend,
  missing-include, checker-coverage and unmatched-suppression diagnostics cannot be
  suppressed this way. A valid declaration may apply to only some build profiles.
  Review unmatched notices for stale exceptions.
- **Coccinelle:** use the installed rule's basename without `.cocci`. Source exceptions
  affect findings, never parser failures. Raw findings remain and matches are reported.
- **CSA:** use an exact enabled checker, such as `core.NullDereference`, not an entire
  checker family. A declaration matches the reported location or an active caller in
  the native path, allowing a caller-specific reason without suppressing a shared
  helper. Earlier completed calls do not match. Unknown checkers fail; unmatched
  declarations remain visible per configuration. Raw logs and plists retain findings.

### Clang-tidy

Use native `NOLINT` comments with an exact enabled check and a reason:

```c
/* NOLINTNEXTLINE(bugprone-too-small-loop-variable) ; Validated count is at most 128. */
for (group = 0; group < group_count; group++)
	process_group(group);
```

`NOLINT(CHECK) ; reason` applies to its physical line; `NOLINTNEXTLINE` to the next
physical line, even if it is blank. Standalone `NOLINTBEGIN(CHECK) ; reason` and
`NOLINTEND(CHECK)` enclose a range. Wildcards and reasonless opening declarations are
rejected. Native suppression removes diagnostics before export, so the inventory
counts declarations. A `checkpatch-suppress` comment cannot suppress a clang-tidy warning.

### Clang-tidy macro exceptions

Use `macro_exceptions` to review an expansion while keeping each native
diagnostic and its notes in the report. Specify the exact enabled check,
diagnostic message, macro name, definition file and reason. Set `origin`
to `project` for a file relative to the project root or `kernel` for a
file relative to one of the current compiler action's kernel trees.
The definition and the configured path must resolve to the same file
inside the declared tree.

```json
{
  "macro_exceptions": [{
    "id": "bugprone-assignment-in-if-condition",
    "message": "an assignment within an 'if' condition is bug-prone",
    "origin": "project",
    "macro": "READ_VALUE",
    "file": "include/read.h",
    "reason": "The statement expression stores the sample in a temporary before returning it."
  }]
}
```

For `bugprone-assignment-in-if-condition`, the last diagnostic note must
identify the declared macro expansion at the `=` operator in its definition.
A call such as `if (READ_VALUE(a = b))` still reports the assignment in
the argument. If the last note lacks a location, an earlier expansion
cannot justify the exception and the warning stays active.
An optional `source_pattern` can further restrict the caller.

Other checks require `source_pattern`. The regular expression must match
at the primary diagnostic offset, and an expansion note must identify the
named macro in the declared file.

## Exact Clang diagnostics

CSA and clang-tidy accept `anchors`. Use a project-relative file for
`origin: project` or a path relative to the action's kernel tree for
`origin: kernel`. Supply the exact `rule`, `message`, a nonempty `source`
array of trimmed consecutive lines and a `reason`. The excerpt must occur
exactly once and end on the reported line. Line numbers follow LF bytes
in the source snapshot. Movement within the file is
allowed. A changed or duplicated excerpt leaves the diagnostic active.
Compiler diagnostics (`clang-diagnostic-*`) cannot use this mechanism.

## Sparse and Smatch

Both accept `kernel_exceptions`. Use the exact kernel-relative `header`,
`message` and `reason`. The driver derives the external tree independently
for each invocation from a unique forced `include/linux/kconfig.h`.

Smatch also accepts `source_exceptions` for named functions.

```json
{
  "source_exceptions": [{
    "file": "src/request.c",
    "function": "finish_request",
    "message": "mixing irqsave and irq",
    "reason": "The saved flags pointer selects the matching unlock operation."
  }]
}
```

Use the function name without parentheses and the full diagnostic text
after the severity. The native log and findings ledger retain reviewed
diagnostics. Frontend failures and truncated analyses always block completion.
