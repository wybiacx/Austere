---
name: code-review
description: Review code changes for correctness bugs, contract drift, and simplification opportunities, producing a severity-ordered findings report with file:line evidence. Use when the user asks to review code, review a diff / commit / branch / PR, audit changes, or check their work for bugs before committing.
---

# Reviewing code changes

Produce a findings report about a set of code changes. This skill is
**report-only**: gather evidence with the read-only capabilities available to
you — git queries, file reading, code search — plus the narrowly bounded
shell-execution uses described below, then report. Do not modify any files —
fixes happen only if the user asks for them after reading the report.

## 1. Determine the review scope

Pick the scope in this order:

- **User named a commit** — review that commit's diff (a hash, branch, tag,
  or relative ref like `HEAD~1`).
- **User named a branch or range** — diff the branch against its base. If the
  base branch has advanced since the branch diverged, a tip-to-tip diff mixes
  in unrelated reverse changes from the base — diff from the merge base
  instead.
- **User named specific files** — restrict the diffs above to those paths.
- **Otherwise (default)** — review the pending working-tree changes: get the
  status overview, then both the staged and unstaged diffs. Untracked files
  have no diff — read them directly.

If a diff is too large to view at once, iterate per file and read each change
in full. Never review from a file-level summary alone.

## 2. Read context, not just the diff

A diff shows what changed, not whether the change is right.

- Read the surrounding code of every non-trivial hunk: the full function or
  class being modified, not just the changed lines.
- Search the codebase for the other usages of changed functions, classes, and
  constants. A changed signature, return shape, or invariant must be checked
  at every call site — including ones the diff never touched.
- Check whether tests and docs that describe the changed behavior were
  updated to match.

## 3. Review dimensions

Evaluate each change against:

- **Correctness** — logic errors, inverted conditions, off-by-one and boundary
  cases, unhandled errors, None/empty inputs, resource leaks, concurrency and
  ordering hazards.
- **Contract consistency** — behavior or API changes that callers, tests,
  docs, or serialized/persisted data still assume the old way.
- **Simplification** — duplicated logic, dead code, or reimplementations of
  an existing utility already available in the codebase.
- **Security red flags** — injection, path traversal, leaked credentials or
  secrets in code or config.

Verify every candidate finding against the real code before reporting it —
re-read the file, trace the actual call path, or run an existing check (see
below). If you cannot confirm a finding, either drop it or explicitly mark it
as uncertain; never present speculation as fact.

## Bounded shell execution

The read-only tools cannot execute anything and may not cover every git
query. Shell execution fills exactly two gaps during a review:

- **Read-only git queries** the dedicated git tools lack — e.g. blame,
  merge-base, content-level history search.
- **Confirming a candidate finding** when static reading cannot settle it —
  run the project's existing tests, linter, or type checker (e.g. a focused
  test around the suspected boundary case).

Such commands may require approval, and shell execution is unavailable in
plan mode — there, report the unsettled finding as uncertain instead of
trying to run it. Never use shell execution to modify files, stage changes,
or commit.

## 4. Report the findings

- Findings come first, ordered by severity: `critical` > `major` > `minor` >
  `nit`.
- Each finding states the defect in one sentence, cites its location as
  `file:line`, and gives a concrete failure scenario or reason.
- Mark unverified items as uncertain.
- End with a short overall assessment (scope reviewed, general quality, any
  areas you could not check).
- If the review is clean, say so plainly — do not invent findings.

Do not edit files, stage changes, or commit as part of the review.
