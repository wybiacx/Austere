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

## Investigate

1. Create a graph, then add an investigation with the original question, normalized targets, scope, horizon and acceptance criteria; set graph metadata investigation_id. Keep unfinished normalization pending. Targets are requests, not accepted facts. Ordinary evidence/explanation work needs no executable model.
2. Record sources and excerpts, keeping observed material separate from claims and analysis acceptances. Give each mechanism its premises, conditions, support, opposition, assumptions and expected observations. Preserve competing mechanisms and disputed readings.
3. Create gaps and tasks for unknowns that could change the answer. Record criticality and a reason for each task disposition. A completed task and a resolved gap are different states.
4. Record each actual probe's request, time/snapshot, response and coverage. Distinguish no match, unavailable, timeout and partial results. These statuses never create facts. Exact repeated requests need a new snapshot or an explicit retry reason.
5. Prefer checks that distinguish competing explanations. query discriminators exposes factual differences between calculated witnesses; no observable difference calls for mechanism evidence or new variables. Suggestions do not guarantee that a source can answer them.
6. Use retire for withdrawals and inspect stale_ids/needs_review_ids. Reassess affected claims, models and tasks; review records a new assessment. Computations cannot be reviewed back into validity: rerun solve with valid inputs. Read [references/examples.md](references/examples.md) for the factory and correction flow.

Every mutation needs the latest --expected-revision and a meaningful --reason. patch preserves omitted fields; arrays replace as a whole. Use batch --input FILE or stdin for inseparable updates and forward references. Version and dependency-reference fields are script-managed. Never edit canonical JSON directly.

Read only needed records: collection get/list, query evidence, query chain, query gaps, query tasks, query results, and graph status. Use --revision REV for historical reads. Current results exclude stale calculations. After interruption, inspect the current revision before retrying; atomic replacement may have completed before its response was lost.

## Calculate when needed

Read [references/causal.md](references/causal.md) before declaring variables, equations, constraints, interventions or scenarios. Supply finite candidate equations with explicit evidence/assumptions; the script searches their combinations and backgrounds. It does not convert causal arrows into equations or discover all real-world mechanisms.

solve performs factual compatibility, intervention and prediction under the same background. Distinguish candidate agreement, known disagreement and a proved result within the declared finite class. A search limit may leave useful partial results. Candidate counts are not probabilities.

## Deliver and revise

Use graph status to inspect target coverage, critical tasks/gaps and invalid results. Address an unanswerable target with a linked gap and explicit bounded/out_of_scope disposition. Do not mark blocked critical tasks complete. report --stop-reason scope_resolved|limited|budget commits a versioned answer and validates the reason; task completion does not improve certainty.

Read [references/reading.md](references/reading.md) for reports. Explain findings, conditions, competing results, gaps and the next useful check in the conversation. Render files when useful or requested; never open a browser automatically. HTML is a read-only offline snapshot with branch and witness comparisons, not a solver.

The Agent drives external investigation. Scripts enforce their own limits and transactions, not a global budget over every external call. When given a finite action budget, reserve capacity to commit updates and deliver the bounded answer; a sourced limited report is preferable to spending the final action on more command discovery. Record actual known costs; do not invent token/query accounting. At 8 MiB a graph rejects oversized commits without dropping history; narrow the study explicitly.
