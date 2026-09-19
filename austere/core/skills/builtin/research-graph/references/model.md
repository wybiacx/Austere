# Representation, version 2

A study is one schema_version: 2 JSON file, capped at 8 MiB including history. Only the script writes it. Version 1 and unknown schemas are rejected without modification; no migration is supplied.

Create with graph create --input FILE: title, question, scope and depth are required; as_of, main_claim_ids and investigation_id are optional. The result gives graph_id and revision. Add an investigation and point metadata investigation_id to it using graph patch or one batch. Pending normalization does not satisfy readiness.

## Records and operations

Use each singular command's get/list/add/patch/retire operations. computation and report-record expose get/list only; solve/report generate them. Every mutation requires --expected-revision and --reason. patch takes {"set": {...}, "unset": [...]} and preserves omitted fields; arrays replace as a whole. IDs are graph-wide unique, at most 64 characters, starting with a letter/digit and otherwise containing letters/digits/_.-. Never reuse retired IDs.

All records require id. The following table lists other fields; optional fields are prefixed with ?. Use focused --help for the exact accepted keys.

| Command / collection | Fields |
| --- | --- |
| node / nodes | kind: entity/event/claim, label; ?detail, ?time_start, ?time_end, assessment |
| source / sources | title, locator; ?publisher, ?published_at, ?origin_group |
| evidence / evidence | source_id, excerpt, locator, collected_at; ?event_time, ?snapshot |
| relation / relations | kind, from_id, to_id, basis; assessment |
| inference / inferences | premise_ids (at least two), conclusion_id (claim), basis; assessment |
| assumption / assumptions | label, rationale, scope; ?status: active/disputed (default active), ?evidence_ids |
| acceptance / acceptances | statement, rationale, status: proposed/active/disputed; ?claim_id, ?evidence_ids, ?assumption_ids, ?constraints |
| mechanism / mechanisms | premise_ids (nonempty), conclusion_id, mechanism, conditions; assessment, ?predictions, ?defeaters, ?branch_id, ?equation_ids |
| investigation / investigations | original_question, scope, horizon, targets, acceptance_criteria (string array), status: pending/ready; ?user_premise_ids |
| gap / gaps | kind, question, target_ids; ?affected_ids, ?witness_ids, ?critical, ?status: open/resolved, ?reason |
| task / tasks | action, target_ids, critical (boolean), status; ?gap_id, ?prerequisite_ids, ?priority (integer, lower first), ?reason, ?coverage |
| probe / probes | task_id, interface, parameters (object), scope, window, requested_snapshot, snapshot, called_at, status, coverage, truncated (boolean), response (saved text); ?response_ids, ?cost, ?retry_reason |
| specification / specifications | label, scope, variables, equations; see causal.md |
| branch / branches | label, specification_id, acceptance_ids |
| intervention / interventions | label, specification_id, assignments; see causal.md |
| scenario / scenarios | label, specification_id, horizon, conditions, verification_indicators; ?assumption_ids, ?evidence_ids; see causal.md |

Assessment fields: status (unverified/supported/disputed/refuted), evidence_ids, opposing_evidence_ids, assumption_ids, origin (reported/derived/inferred), branch_id, confidence (low/medium/high) and confidence_reason. Confidence requires a reason and is never computed from source counts. An active acceptance needs evidence or an explicit assumption. An assumption's active status means an available explicit premise, not a verified fact or a choice imposed on all models.

A target is an object with id and kind: fact/explanation/counterfactual/scenario. Fact/explanation targets need node_id. Computed targets need branch_id, intervention_id and outcome; scenario targets also need scenario_id. Optional disposition is pending/bounded/out_of_scope; bounded/out_of_scope requires reason and gap_ids pointing to gaps that name this target. Targets never create facts. Explanation coverage requires an accepted/grounded target and a supported applicable mechanism, or explicit gap disposition.

Evidence records preserve what was obtained; nodes can represent attributed source claims. An acceptance separately states what this analysis treats as a premise. Preserve event, publication and collection times separately; use ISO event times when known and omit unknown precision. origin_group connects common-source copies without assigning confidence. Save a source snapshot/version identifier when available; immutable evidence versions also preserve the captured excerpt.

## Relationships and provenance

precedes and causes/contributes_to connect events; supports/refutes connect an event/claim to a claim; involves connects an event to an entity. Joint inferences require all premises. Mechanisms can join event/state claims, with conditions and alternative branches. Candidate causality may contain feedback; chronological order and positive argument dependencies remain acyclic. Executable models have a separate DAG check. Do not invent time steps to eliminate unresolved feedback.

Every record may have depends_on: record IDs for additional semantic inputs. The script pins inferred and explicit inputs into dependency_refs: [{"id": "A", "version": 1}]. References can address evidence, assumptions, mechanisms, constraints, calculations or other records. Navigational links such as affected_ids do not claim their targets as proof.

version, dependency_refs, stale, needs_review, retired and superseded_by are managed fields: never pass them to add or patch. Substantive updates append immutable versions; stale propagation also records new effective versions. history includes version pointers and metadata sufficient to reconstruct any recorded graph revision. Historical evidence is preserved, not rewritten to today's interpretation. Historical state is readable with --revision REV on get/list, graph summary/status, query, history and render; there is no history restore command.

retire keeps the record; --superseded-by can identify its successor. Upstream changes invalidate dependent records and reopen linked tasks. review explicitly reassesses non-computed records and pins current inputs; it cannot restore a calculation. Recompute with solve after relevant inputs are valid. Stale computations remain inspectable with computation get or query results --include-stale but never support current answers. Whole-snapshot reports become stale when the study changes.

## Gaps, tasks and probes

Gap kinds: fact, mechanism, background, disagreement, conflict, applicability, search, capability. Critical conflicts default to requiring explicit handling. Task statuses: pending/completed/exhausted/blocked/out_of_scope. All non-pending task dispositions require reason; exhausted also requires coverage. Gap resolution requires reason and is independent of task completion.

Probe statuses: ok/no_match/unavailable/timeout/partial. None automatically changes a fact, acceptance or task. coverage describes limits even on success. cost contains only actual available nonnegative numeric measures; omit unknown costs. The duplicate key is task + interface + parameters + source scope + window + requested snapshot. Repeating it requires retry_reason, or a genuinely new requested snapshot.

Read graph status before a final report. scope_resolved requires normalized nonempty targets, coverage or reasoned disposition for each target, and no unhandled critical tasks/conflicts. Completed/exhausted checks can leave an explicitly documented gap. limited means actionable work is exhausted or blocked; budget is an explicit resource stop. If the last action finishes the scope, a requested budget stop is reported as scope_resolved. Query depth and stopping reason do not change a calculation's certainty.

## Atomic updates

batch accepts an array of add/patch/retire/review operations using plural collection names. Metadata uses collection: metadata and op: patch. Forward references resolve against the final batch. Invalid references, invalid provenance, stale revisions or capacity overflow reject the entire transaction. Same-directory atomic replacement and an OS lock protect the file. After interruption, reread before retrying.

Example batch:

```json
[
  {"op":"add","collection":"assumptions","record":{"id":"A1","label":"Mechanism candidate","rationale":"Explicit unverified premise","scope":"This case"}},
  {"op":"patch","collection":"metadata","set":{"title":"Revised investigation"}}
]
```

Ordinary reads default to 20 items and cap at 100; use next_offset. Research files are independent of Austere sessions and conversation rollback. Do not claim a global query/token budget is enforced by this portable script.
