# AGENTS.md

This always-injected file governs how agents work in this repository. Keep it
focused on execution rules, not architecture, runtime contracts, or feature status.
Project knowledge and task-specific documentation entry points belong in
[Agent Reference](doc/agent_reference.md).

## Reading Documentation

- Use progressive disclosure when project knowledge or task-specific contracts are
  needed: start with Agent Reference's task index or contents, locate the relevant
  heading, anchor, or symbol, then read that section. Clear, simple tasks may start
  directly with the relevant files. Consult or expand the reference as dependencies
  or unresolved questions arise; do not load it in full by default. Short documents
  may be read in full.
- Document labels distinguish usage guides, configuration, architecture, contracts,
  and history. Markdown headings and stable anchors provide navigation; preserve
  anchors and referenced decision IDs when reorganizing documentation.
- `doc/notes/`, `doc/issues/`, and versioned guides under `release_note/` are
  historical records, not current authority. Read their status notices and follow current references.
- If contracts, implementation, and tests disagree, state the conflict and establish
  intended behavior from current requirements and applicable contracts. Do not
  silently assume any one source is correct. Resolve clear cases within the
  authorized scope; ask when intent or a contract change requires a user decision.

## Change Discipline

- Inspect the affected behavior and nearby tests before editing. Keep changes scoped
  to the request, preserve existing work, and avoid unrelated refactoring.
- Keep each detailed contract in one owning document. Update its documentation and
  relevant tests when behavior changes; use links instead of copying explanations.
  Do not rewrite historical records to make them describe the current implementation.
- Do not run dependency sync, builds, or cleanup merely to inspect documentation.
  Stage, commit, or publish changes only when requested.
- Before every commit, run `python scripts/project_version.py check --today`.
  If stale, run `python scripts/project_version.py update`, then include
  `pyproject.toml` and `uv.lock` in the commit. Keep the user-set major/minor;
  follow the [version policy](doc/gitlab_ci.md#project-version) for date generation.
- API-key checks report existence only, never values, lengths, or transformed values.

## Verification Policy

- Prepare test dependencies using the [test layout](doc/test_suite_layout.md).
  Host protocol or TypeScript example changes require generated-type freshness
  and strict type checks; use the [Host verification commands](doc/host_protocol.md#host-typescript).
- During iteration, run focused tests for the affected behavior. Before delivering
  core/app/TUI code changes or package-layout changes, run the full suite with
  `uv run pytest`. For import, packaging, or code-style changes, additionally run
  `uv run ruff check .`.
- For packaging changes or Cython compatibility fixes, follow the
  [installed-wheel verification workflow](doc/gitlab_ci.md). Exercise affected
  entry points and behavior in the installed package; source tests and import-only
  checks do not prove compiled runtime behavior.
- Run the full suite in an environment that supports the required cache access,
  subprocesses, PTYs, and sandbox backends. If the execution sandbox blocks a
  required capability, rerun the affected checks outside it with the required
  authorization, and report the restriction.
- Documentation-only edits do not trigger the full-suite requirement. Check changed
  claims, links, and anchors. For prompt/instruction edits, also run relevant
  structural tests and measure cost with
  `uv run python scripts/prompt_inventory.py --workspace . --tool-mode sandbox`.
- Preserve test isolation and platform conditions. Do not weaken assertions or add
  skips to obtain a passing result. Test ownership and shared-helper conventions
  are documented through Agent Reference's verification entry point.
- Report what was actually checked, failures, and remaining gaps. Structural prompt
  tests do not prove real-model behavior; simulated UI tests do not prove physical
  terminal, clipboard, SSH, or Windows behavior. If a required check cannot run,
  explain the blocker rather than claiming verification.
