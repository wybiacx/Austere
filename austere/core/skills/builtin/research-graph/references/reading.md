# Reading and delivery

Lead with the answer, conditions and confidence basis, then evidence and alternatives. Preserve claim-level locators. Use the user's language for labels and prose; CLI field names are stable identifiers.

## Focused inspection

- graph summary GRAPH: question, main judgments, revision and counts.
- graph status GRAPH: target coverage, critical tasks/gaps, eligibility and stale results.
- COLLECTION get/list GRAPH: canonical records, including versions and historical flags.
- query chain GRAPH --view timeline|causal|reasoning --focus ID: complete adjacent arguments, including all joint premises.
- query evidence GRAPH --for ID: direct evidence; --transitive follows recorded argument premises. Retired objects stop transitive traversal; direct historical inspection remains available.
- query gaps/tasks/discriminators/results GRAPH: bounded investigation views. Results exclude stale records unless --include-stale is explicit. Discriminators are at most 100 suggestions, not all possible queries.
- history GRAPH and read commands with --revision REV: inspect the immutable historical snapshot; never change today's state.

## Answer snapshots

report GRAPH --stop-reason scope_resolved|limited|budget --expected-revision REV --reason TEXT commits a checked answer record. It contains target status, per-branch mechanism groups, current calculations, conditions, gaps, stopping reason and provenance. Later study mutations invalidate the report; old versions remain historical records. A normal render during unfinished work is a snapshot, not a claim of completed investigation.

render GRAPH --format html|markdown|mermaid|json --output PATH writes an explicit file outside the canonical directory. Existing output requires --overwrite. It never opens a browser. --revision selects a historical graph. JSON is the whole canonical graph and rejects view/focus/branch/computation/stop-reason selectors.

Other formats accept --view and --focus. --branch and --computation select a coherent branch/result; stale computations cannot be selected as current results. Markdown includes calculation levels, values, witnesses, assumptions, scenario conditions and gaps. Mermaid remains a selected graph projection, not the full report. --stop-reason verifies an explicitly final rendering; without it unresolved snapshots have no stopping reason.

HTML retains the full snapshot and uses selectors only for the initial view. Choose a branch, calculation and model/background witness to compare factual and intervened assignments. The model view shows equation inputs; they do not each assert sufficient causation. All equation inputs remain visible under graph filters. Read the selected equations' assumptions and accepted branch conditions beside the result. The browser displays saved calculations; it never solves, fetches sources or updates the study.

Joint arguments in ordinary graph views retain every required premise, including visibly withdrawn ones, even across search, filtering or neighborhood boundaries. A retired argument is omitted. Generic unverified causal candidates remain exploratory records; do not merge incompatible candidates into a main mechanism chain.

Keep computed certainty separate from semantic confidence: class_determined means only within the declared equations and accepted constraints. candidate_agreement can conceal unexplored alternatives; known_disagreement is a valid answer. Empty exhausted results mean incompatibility, never vacuous certainty. Future scenarios must retain horizon, world-specific conditions and later verification indicators.

Files and reports do not follow conversation rollback. Inspect the revision after interruption before retrying. Historical graph versions reconstruct past inputs and answers, not the truth of their underlying sources.
