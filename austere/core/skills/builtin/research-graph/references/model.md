# Representation, version 1

The canonical graph is a schema-version-1 JSON file. The script manages IDs, revisions and validation; use its focused --help rather than writing graph JSON directly.

Create with `graph create --input metadata.json`. Metadata requires title, question, scope and depth; as_of and main_claim_ids are optional. The result supplies graph_id and revision. Each record command uses an explicit graph ID; updates require --expected-revision and --reason.

`add` inserts a complete new record and rejects duplicate IDs. `patch` accepts `{"set":{"label":"New label"},"unset":["detail"]}`: omitted fields remain, arrays replace as a whole, required fields cannot be removed. id, kind and managed flags cannot be patched. IDs are graph-wide unique, stable, at most 64 characters, start with a letter or digit, and otherwise allow letters, digits, underscores, periods or hyphens.

| Collection | Required fields | Optional fields |
| --- | --- | --- |
| nodes | id, kind (`entity`, `event`, `claim`), label | detail, time_start, time_end, assessment fields |
| sources | id, title, locator | publisher, published_at, origin_group |
| evidence | id, source_id, excerpt, locator, collected_at | retirement fields |
| relations | id, kind, from_id, to_id, basis | assessment fields |
| inferences | id, premise_ids (at least two), conclusion_id, basis | assessment fields |
| questions | id, question, next_step | affected_ids, status (`open`, `resolved`) |

Assessment fields: `status` (`unverified`, `supported`, `disputed`, `refuted`), `evidence_ids`, optional `confidence` (`low`, `medium`, `high`) with `confidence_reason`. Confidence is a qualitative assessment, never a calculation based on source count. A supported claim/argument requires evidence or a grounded inference. Events, relations and claims have independent status. `needs_review` is an additional flag, not an automatic refutation.

Times use ISO dates or datetimes when known. Omit unknown event times instead of inventing precision. Evidence collection time records when the material was obtained. A locator can be an HTTP(S) URL or local file location; evidence locator identifies the passage, page or line. `origin_group` connects copies to the same original source.

Relations:

- `precedes`: event → event; chronological order only.
- `causes`, `contributes_to`: event → event; distinguish causation from contributing conditions.
- `supports`, `refutes`: event/claim → claim; the edge has its own evidence and assessment.
- `involves`: event → entity; participation, not a causal claim.

An inference joins all `premise_ids` into one `conclusion_id` (a claim). Its premises are jointly required; they are not independent sufficient proofs. The reader shows this as a junction. Independent alternatives use separate support relations or separate inferences.

Chronology, causal-event and positive argument dependencies cannot form cycles. Represent feedback across distinct time-indexed events. Refutation and participation are separate relationship types, not circular proof.

Use the collection's `retire` command for withdrawals, optionally with --superseded-by pointing to the successor. Retired IDs cannot be reused. Changes retain their reason and version; material upstream revisions mark dependent judgments for review without discarding other evidence paths. After reassessment, use the `review` command to clear those flags. Unsupported schemas are preserved and refused, never silently rewritten.

One update is atomic: invalid references, cycles or a stale revision reject the whole batch. Ordinary reads paginate; large studies should use focused views rather than repeatedly loading all records. The current single-graph storage guard is 8 MiB including revision metadata.

Batch input is an array of operations, for example:

```json
[
  {"op":"add","collection":"nodes","record":{"id":"N1","kind":"event","label":"Launch"}},
  {"op":"patch","collection":"metadata","set":{"title":"Launch study"}}
]
```

Use plural collection names shown in the table (evidence is unchanged). Patch operations include id, set and/or unset; retire includes id and optional superseded_by; review includes collection and id. All forward references resolve against the final batch. `needs_review` is output only. Withdrawals or redirects mark old and new downstream conclusions for reassessment while preserving other evidence paths.
