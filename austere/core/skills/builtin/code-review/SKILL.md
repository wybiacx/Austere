---
name: code-review
description: Review code changes for correctness bugs, contract drift, and simplification opportunities, producing a severity-ordered findings report with file:line evidence. Use when the user asks to review code, review a diff / commit / branch / PR, audit changes, or check their work for bugs before committing.
---

# Reviewing code changes

Produce a findings report about a set of code changes. This skill is
**report-only**: gather evidence with the read-only capabilities available to
you — git queries, file reading, code search — plus the narrowly bounded
shell-execution uses in step 4, then report. Do not modify any files — fixes
happen only if the user asks for them after reading the report.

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

Context reading serves one question: is this change right? A problem you
notice in surrounding code that the change did not cause is not a finding —
note it for the pre-existing observations section (step 6) and return to the
diff.

## 3. Evaluate the review dimensions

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

## 4. Verify each candidate finding

Every candidate goes through two checks before it may enter the report —
failing the first excludes it outright; an unverified failure on the
second reports only as uncertain (step 5):

- **The introduced-by-change gate.** Did the change introduce the defect, or
  newly expose it (make a previously latent problem reachable)? Check what
  the code did before the change — the old side of the diff, history, blame.
  A problem that exists identically with the change reverted is pre-existing:
  it belongs in the pre-existing observations section, never in the findings
  list.
- **Verify the failure, not just the premise.** Confirming a background fact
  (an API contract, a runtime behavior) does not confirm the finding. Trace
  the concrete path from the changed code to the wrong outcome, and check
  whether the change itself already mitigates it — a mitigation in the same
  hunk defeats the finding.

Static reading settles most candidates: re-read the file, trace the actual
call path. Shell execution fills exactly two gaps — read-only git queries the
dedicated git capabilities lack (blame, merge-base, content-level history
search), and running the project's existing tests, linter, or type checker to
confirm a candidate that reading cannot settle. Such commands may require
approval, and shell execution is unavailable in plan mode — there, report the
unsettled candidate as uncertain instead of trying to run it. Never use shell
execution to modify files, stage changes, or commit.

## 5. Assign severity

- **critical** — verified defect introduced or newly exposed by the change
  that loses or corrupts data, breaks the changed code's primary function,
  or opens a security hole. A concrete failure scenario is mandatory.
- **major** — verified defect introduced or newly exposed by the change that
  produces wrong behavior in realistic use: a broken caller, contract, or
  boundary case. A concrete failure scenario is mandatory.
- **minor** — real but contained: an edge case with limited impact, a
  misleading contract, a missing test for changed behavior. Reasoned
  argument is acceptable.
- **nit** — style, naming, clarity, or a small simplification opportunity.

A concrete failure scenario names inputs or state and the wrong outcome that
follows; a chain of plausible reasoning is not one. A finding whose failure
you could not verify is uncertain: it caps at minor and must state what
verification you attempted and why it did not settle the question.
Pre-existing problems take no severity at all.

## 6. Report the findings

- Findings come first, ordered by severity: `critical` > `major` > `minor` >
  `nit`.
- Each finding states the defect in one sentence, cites its location as
  `file:line`, and gives its failure scenario (critical/major) or rationale
  (minor/nit). Mark uncertain findings as such.
- Then a **Pre-existing observations** section, only if there are any:
  problems the change did not introduce, unranked, one line each with a
  `file:line` citation.
- End with a short overall assessment (scope reviewed, general quality, any
  areas you could not check).
- If the review is clean, say so plainly — do not invent findings.
