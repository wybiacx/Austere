---
name: research-graph
description: Maintain revisable evidence, mechanism hypotheses and investigation tasks; compute finite counterfactuals and conditional scenarios when needed. Use for multi-event investigations, dependent judgments or competing explanations. Simple fact lookups need only an evidence list.
---

# Research investigations

Use the agreed requirements and the user's language. The intelligence role resolves missing research requirements; this skill does not bypass that gate. Scripts validate structure and computations, not whether sources or mechanisms are true.

## Start or continue

Use the skill loader's actual Python 3.12+ interpreter and scripts/research.py paths through the available execution tool. The scripts need only the standard library. Resource URIs are for reading, never execution; do not copy scripts or install dependencies. Follow ordinary shell approval. If execution is unavailable or denied, deliver a sourced report and identify what could not be maintained or computed.

Read research.py --help once to discover operations. Consult a subcommand's help only when its arguments remain unclear after the relevant reference; do not repeat known help or inspect every CRUD command before acting. Reuse known record shapes and batch independent edits. Run graph list first and continue the matching study after follow-ups or context loss. The default store is .austere/research/ under the shell working directory; --root DIRECTORY before the subcommand selects another location.

Read [references/model.md](references/model.md) before the first graph or a schema-sensitive update. Only schema v2 is supported. Old files remain untouched; there is no migration or conversation rollback for these files.

## Investigate in rounds

Create a graph and an investigation with the original question, normalized targets, scope, horizon and acceptance criteria; set graph metadata investigation_id. Keep unfinished normalization pending. Begin with the known local events, evidence and gaps; targets and proposed connections are not accepted facts. Ordinary evidence/explanation work needs no executable model.

Use the current graph to choose a focused investigation round, then commit its findings before choosing dependent follow-up work:

1. Read graph status and the relevant records. Select a consequential gap/task and explain how checking it could change a target answer. Create missing tasks with criticality and target links. query discriminators compares calculated witnesses; with no calculations, compare recorded mechanisms and their expected observations. Observational agreement calls for mechanism evidence or new variables. Check for plausible alternatives outside the current graph as the main explanation develops.
2. Execute the selected check or a small group of independent checks. Record each actual probe's request, time/snapshot, response and coverage. Distinguish no match, unavailable, timeout and partial results; none creates a fact. Exact repeated requests need a new snapshot or explicit retry reason. A result that changes the premise of a queued check requires replanning before that check runs.
3. Commit the local changes: sources/excerpts, claims and acceptances, supported event relations, candidate mechanisms, and task/gap dispositions. Preserve the distinction between temporal and causal connections. Give mechanisms their joint premises, conditions, support, opposition, assumptions and expected observations. Use retire for withdrawals, inspect stale_ids/needs_review_ids, and reassess affected inputs; review records a new assessment but cannot restore a computation's validity. Recompute invalid calculations with solve when needed for the answer. A completed task and a resolved gap remain different states.
4. Recheck graph status. Summarize the checked question, evidence obtained, changes to the graph/answer, remaining gap, and next action with its reason. Put evidence and outcomes in the existing records, mutation reasons and task dispositions; use concise progress text for the round summary. A round may narrow, split or retract an explanation, or document a capability limit without growing the graph. Continue from the revised state or deliver with a justified stopping reason.

Rounds are an Agent workflow, not a new record type or one-to-one graph revision. A round may need several atomic commits. Continue within the agreed scope and permissions without a user checkpoint each round. Use solve and render when the question or delivery needs them, rather than on every round. Read [references/examples.md](references/examples.md) when applying the factory or correction flow.

Every mutation needs the latest --expected-revision and a meaningful --reason. patch preserves omitted fields; arrays replace as a whole. Use batch --input FILE or stdin for inseparable updates and forward references. Version and dependency-reference fields are script-managed. Never edit canonical JSON directly.

Read only needed records: collection get/list, query evidence, query chain, query gaps, query tasks, query results, and graph status. Use --revision REV for historical reads. Current results exclude stale calculations. After interruption, inspect the current revision before retrying; atomic replacement may have completed before its response was lost.

## Calculate when needed

Read [references/causal.md](references/causal.md) before declaring variables, equations, constraints, interventions or scenarios. Supply finite candidate equations with explicit evidence/assumptions; the script searches their combinations and backgrounds. It does not convert causal arrows into equations or discover all real-world mechanisms.

solve performs factual compatibility, intervention and prediction under the same background. Distinguish candidate agreement, known disagreement and a proved result within the declared finite class. A search limit may leave useful partial results. Candidate counts are not probabilities.

## Deliver and revise

Use graph status to inspect target coverage, critical tasks/gaps and invalid results. Address an unanswerable target with a linked gap and explicit bounded/out_of_scope disposition. Do not mark blocked critical tasks complete. report --stop-reason scope_resolved|limited|budget commits a versioned answer and validates the reason; task completion does not improve certainty.

Read [references/reading.md](references/reading.md) for reports. Explain findings, conditions, competing results, gaps and the next useful check in the conversation. Render files when useful or requested; never open a browser automatically. HTML is a read-only offline snapshot with branch and witness comparisons, not a solver.

The Agent drives external investigation. Scripts enforce their own limits and transactions, not a global budget over every external call. When given a finite action budget, reserve capacity to commit updates and deliver the bounded answer; a sourced limited report is preferable to spending the final action on more command discovery. Record actual known costs; do not invent token/query accounting. At 8 MiB a graph rejects oversized commits without dropping history; narrow the study explicitly.
