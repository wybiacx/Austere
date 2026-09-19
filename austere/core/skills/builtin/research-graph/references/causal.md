# Finite causal models and conditional scenarios

Use only when a question benefits from executable mechanisms. General evidence work does not require equations. The kernel computes within an explicit finite class; it cannot establish that the class contains the world's true mechanism.

## Specification

A specification has id, label, scope, variables and equations. Variables require id, role (background/endogenous), domain, meaning, entity and time; node_id optionally connects the variable to an evidence-graph node. A domain is a nonempty unique array containing only booleans or only nonempty strings. Numerical/continuous values and probability distributions are not supported. Unknown background values are enumerated, never filled with a default.

Every endogenous variable has one or more candidate equations. Each equation has an ID unique within this specification, target, expression, and at least one evidence_ids, assumption_ids or acceptance_ids entry. These are distinct candidates, not a vote. The program enumerates one equation per variable, rejecting cyclic combinations, then enumerates backgrounds. Different branches select accepted constraints over this same class.

The expression language is JSON, not Python. Only these exact shapes are accepted:

```json
{"op":"const","value":true}
{"op":"var","name":"R"}
{"op":"and","args":[{"op":"var","name":"R"},{"op":"var","name":"D"}]}
{"op":"or","args":[{"op":"var","name":"F"},{"op":"var","name":"P"}]}
{"op":"not","arg":{"op":"var","name":"H"}}
{"op":"eq","left":{"op":"var","name":"state"},"right":{"op":"const","value":"open"}}
{"op":"in","arg":{"op":"var","name":"state"},"values":["open","closed"]}
{"op":"if","test":{"op":"var","name":"S"},"then":{"op":"const","value":"stopped"},"else":{"op":"const","value":"running"}}
```

Boolean operators require boolean inputs; equality and conditional branches require matching types. Every possible expression output must belong to the target domain. Expressions are limited to 256 nodes and 32 nesting levels. A parent reference establishes an evaluation dependency, not a claim that changing it always changes the output.

## Acceptances and branches

An acceptance separates semantic interpretation from raw evidence. Active acceptances require rationale and evidence or assumptions. A branch has specification_id and acceptance_ids. Its active acceptance constraints are conjoined; conflicting readings belong in separate branches, not silently combined.

Each constraint has kind, variable, allowed:

```json
{"kind":"fact","variable":"S","allowed":[true]}
{"kind":"background","variable":"U_P","allowed":[false,true]}
{"kind":"equation","variable":"P","allowed":["power_independent"]}
```

fact applies to endogenous factual values, background to background variables, and equation to equation IDs available for that target. A statement in the source does not become a constraint until explicitly accepted. If an input is stale/retired, reassess it and any affected specifications/branches before solving. review cannot make an input valid while required dependencies remain invalid.

## Interventions and solve

An intervention has specification_id and assignments, such as {"R":false}; an empty object is an identity intervention. Targets must be endogenous and values must be in-domain. Intervention replaces their equations with constants, retaining the same background and recomputing downstream values. Factual constraints are checked before intervention, not imposed again afterwards.

```text
research.py solve GRAPH --branch B1 --intervention I1 --outcome S   --expected-revision REV --reason 'Compare accepted mechanisms'
```

The active investigation must be normalized with status ready. Each solve uses a fixed graph snapshot and appends a computation; a revision conflict before commit discards publication. Default bounds are --max-checks 10000 and --timeout 10 seconds. Model combinations (including cyclic rejections) and background checks consume work. At most 1000 witnesses are retained per solve; reaching that storage bound returns partial. Records preserve completed work only. Larger requested finite budgets do not remove the graph's 8 MiB capacity limit.

Computation results include values, witnesses (selected equations, background, factual and counterfactual assignments), compatibility counts and two separate states:

- enumeration_status: partial/exhausted.
- result_status: lower_bound/exact.

A witness supports a possible value. Exactness requires every allowed outcome value to have a witness, or complete enumeration of the declared class and backgrounds. Thus both Boolean values can be exact even while enumeration is partial. A singleton is class_determined only with exactness and a nonempty witness. Otherwise it is candidate_agreement. Multiple values show known_disagreement. No witness under partial search is no_witness; an exhausted empty class is incompatible. Timeouts and candidate counts are never proofs or probabilities.

Stored computations are replay-checked against their immutable input prefix when validated/imported; caller-supplied flags cannot turn an incomplete result into an exhaustive proof. query results returns current computations. query discriminators provides up to 100 suggestions from opposite witnesses: observable factual differences, or the need for mechanism evidence when recorded facts coincide. These are suggestions, not an exhaustive optimal query policy.

## Future scenarios

A scenario requires specification_id, horizon, conditions and nonempty verification_indicators, plus explicit evidence/assumption basis. Each condition distinguishes the world it constrains:

```json
{"world":"baseline","variable":"H","allowed":[false]}
{"world":"intervention","variable":"L","allowed":[false]}
```

Run solve with --scenario ID. History constrains factual backgrounds; unobserved future backgrounds remain variable. Define future variables and persistence mechanisms explicitly rather than assuming today's state continues. A scenario that eliminates every otherwise compatible case is scenario_incompatible, not a contradiction of the entire base model. Effects compare factual and intervened values for the same witness. Conditions directly restricting the intervened outcome remain visible conditions, not discovered intervention effects.
