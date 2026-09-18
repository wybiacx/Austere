---
name: research-graph
description: Maintain evidence-backed event, causal and inference chains using portable Python scripts and research files. Use for multi-event investigations, causal attribution, dependent judgments or competing explanations; simple factual lookups do not need a graph.
---

# Research graphs

Use the user's agreed research depth and language. The intelligence role confirms missing requirements before investigation; this skill does not bypass that gate. Structural validation does not establish that a claim is true.

## Start or continue

The entry point is [scripts/research.py](scripts/research.py), requiring Python 3.12+ and only its standard library. Use the actual script and interpreter paths supplied by the skill loader with the available bash/shell tool. Resource URIs are for reading, not executable paths. Follow ordinary execution approval and sandbox policy. If execution is unavailable or denied, explain the limitation and deliver a sourced report without claiming to maintain a graph.

Begin with `research.py --help`, then the relevant subcommand's `--help`. Substitute the supplied real paths; do not copy scripts into the workspace or install dependencies. In another agent, use a Python 3.12+ interpreter and this skill's local script path.

The default store is `.austere/research/` relative to the shell working directory. An explicit `--root <directory>` before the subcommand selects another store. Run `graph list` first and reuse the matching study after follow-ups, compaction or resume. Read [references/model.md](references/model.md) before creating the first graph.

## Investigate and update

1. Define the question, scope, depth, cutoff and provisional judgments. Use `graph create --input <metadata.json>`; it returns the graph ID and revision.
2. Map available sources to subquestions. Use source/evidence/node commands to store relevant excerpts, original locators and separate event/publication/collection times. Shared-origin copies are not independent corroboration.
3. Use `relation` for event order, causal hypotheses, support or refutation; use `inference` for jointly required premises. Read [references/examples.md](references/examples.md) for disputed explanations and withdrawals.
4. Use each collection's `get/list` for canonical records. `patch` preserves omitted fields; `set` assigns fields and `unset` removes optional fields. Supply the latest `--expected-revision` and a meaningful `--reason` for every update. Never edit the graph JSON directly.
5. Use `batch` for inseparable changes or forward references. It accepts an array of small operations, validates the final graph, and commits one revision. Put substantial JSON in an input file or stdin rather than enormous shell arguments.
6. Use `retire` for withdrawals, retain competing evidence, and inspect returned `needs_review_ids`. Changes can affect old and new conclusions and their downstream judgments. Run `review` only after reassessment.
7. Read only what is needed: `query evidence --for <id>` reads direct evidence; `--transitive` follows argument premises. `query chain --focus <id>` returns adjacent whole arguments, including every joint premise. `query gaps` and `history` paginate their collections.

Success output is compact JSON; errors include a code and location where available. On a revision conflict, reread and reassess the patch. On validation failure, correct the batch. After an interrupted command, inspect the current revision or directory before retrying: file replacement may have completed even if its response was lost. Do not retry denied execution through another mechanism.

## Deliver

Keep `main_claim_ids` focused on judgments answering the question. Explain the main chain, confidence basis, counterevidence and gaps; never invent connecting evidence. Stop at the agreed depth or budget, allowing a disputed or disconnected result.

Read [references/reading.md](references/reading.md) when producing reports. `render` writes JSON, Markdown, Mermaid or offline HTML to an explicit path outside the canonical research directory. It never opens a browser. Existing outputs require explicit `--overwrite`.

Research files are authoritative across conversations; they are not session state. Conversation rollback does not revert script writes, and `history` records reasons rather than restorable snapshots. Existing JSON graph exports can be imported explicitly; this skill does not migrate old Austere sessions. After context loss, reread the directory and needed references rather than creating a new study.
