# Investigation decisions

## Factory: observations do not select a mechanism

This is a constructed example of successive checks, not a fixed number or order of rounds. Begin with the requested shutdown explanation, verify the available event records and link their evidence. Keep unknown causal connections as candidates. The initial graph can contain rain, flood and shutdown without asserting which path caused the shutdown.

When the question also asks whether shutdown would occur without rain, define Boolean R (rain), D (insufficient drainage), F (flood), P (power interruption), S (shutdown), and background U_R, U_D, U_P. Candidate equations:

```text
R = U_R
D = U_D
F = R AND D
S = F OR P
P = U_P           [candidate eP0]
P = R AND U_P     [candidate eP1]
```

Attach explicit mechanism assumptions to every equation; four observed values do not prove the functional forms. Accept R=D=F=S=true from material. For intervention R=false, the two models have four compatible backgrounds in total and outcomes {false,true}.

Use each result to choose the next round:

| Current uncertainty | Focused check and update | What follows from the result |
| --- | --- | --- |
| Was power interrupted in this case? | Create a background gap and critical power-record task; record the probe and accept P=true only if supported. | Two witnesses still give opposite counterfactuals. Close the fact task while retaining the mechanism gap. |
| Was the interruption independent of rain? | query discriminators now calls for mechanism evidence. Check the outage's cause and applicability of maintenance material. | Support for independence may constrain the branch; ambiguous material preserves both candidates; unavailable material leaves a capability limit. |

Reconfirming P=true cannot distinguish independent interruption from rain-triggered interruption. The second check is selected because the first left that specific uncertainty. If the first returns a different fact, revise the candidate backgrounds and choose the next check from that state instead.

If maintenance material justifies an explicit assumption that power would remain interrupted without rain, add an acceptance constraint {"kind":"equation","variable":"P","allowed":["eP0"]} and select it in the branch. Under this assumption, removing rain alone or power alone leaves shutdown true; jointly removing both makes it false. This does not mean either path has no causal role.

## Correction

If the maintenance source later proves unrelated to this outage, retire/revise that acceptance or assumption. Read stale_ids, query results and graph status. Dependent branch/compute/report records are invalid. Preserve the original outage observation. Remove the invalid constraint from the branch, reassess affected inputs, and solve again. Do not clear a computation flag with review; it cannot restore validity.

This correction is another round: the outage observation remains, the mechanism choice is withdrawn, and the counterfactual disagreement reopens. The graph need not gain an event for the round to matter. Resume from the reopened gap, rather than continuing a plan that assumed independent power failure.

Use the existing graph, not a duplicate. Historical get/render --revision REV explains the old conditional answer without presenting it as today's conclusion.

## Future delivery

Introduce future persistence, inventory and replacement-capacity variables with explicit meanings and assumptions, for example S_future=S AND U_persist and L=S_future AND C AND NOT H. A scenario that assumes persistence, inventory shortage and no alternative capacity constrains the baseline world. Intervening H=true recomputes L; the baseline H=false condition must not be reapplied to the intervention. Verification indicators include inventory coverage days and the arrival time of replacement capacity.

## Unavailable source

A failed maintenance lookup creates a probe with unavailable/timeout and the actual coverage limit. It does not establish P=false or refute either mechanism. If the key task is blocked and nothing else is actionable, deliver limited. A scoped archive searched without a match may justify task status exhausted with coverage, while the mechanism gap remains open. State those limits in the answer.
