# Decision examples

## Event order does not establish causality

Supplier shutdown and delayed delivery may both have records. Add an event-order relationship if dates support it. Keep the proposed causal connection unverified until procurement dependency, inventory and alternative suppliers have been checked. Record that missing evidence as a question affecting the causal relationship and downstream conclusion.

## Joint premises

“The supplier stopped production” and “the buyer lacked inventory” together can support a supply disruption hypothesis. An `inferences` record with both node IDs and one conclusion records this dependency. Do not add two separate supported edges that imply either premise alone establishes the hypothesis.

```json
{
  "id": "I1",
  "premise_ids": ["N1", "N2"],
  "conclusion_id": "C1",
  "basis": "Both a supply interruption and insufficient inventory are required for this explanation.",
  "status": "unverified"
}
```

## Competing explanations

Logistics delay and manufacturing delay can remain separate claims. Attach supporting and opposing evidence to each, and keep a question describing the record that would discriminate them. More search hits for one story do not eliminate the other; identify syndicated copies with `origin_group`.

## Retraction or correction

If an original report is withdrawn, retire its evidence. Read the graph again and examine the marked dependents. A conclusion with another valid evidence path may remain supported after review; a conclusion dependent only on the withdrawn material must change status. Record why, then clear review flags for the records actually reassessed.

## Context loss and unavailable sources

After compaction, list saved graphs, read the matching graph, and reload the relevant skill references if absent. An unavailable webpage does not erase an earlier captured excerpt; disclose when it was captured and that the original cannot currently be checked. A search with no results is a gap, not proof of nonexistence.
