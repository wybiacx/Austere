# Investigation decisions

## Factory: observations do not select a mechanism

This is a constructed example. Define Boolean R (rain), D (insufficient drainage), F (flood), P (power interruption), S (shutdown), and background U_R, U_D, U_P. Candidate equations:

```text
R = U_R
D = U_D
F = R AND D
S = F OR P
P = U_P           [candidate eP0]
P = R AND U_P     [candidate eP1]
```

Attach explicit mechanism assumptions to every equation; four observed values do not prove the functional forms. Accept R=D=F=S=true from material. For intervention R=false, the two models have four compatible backgrounds in total and outcomes {false,true}.

Create a background/mechanism gap and a critical task to check power. Record the actual probe. Accepting P=true leaves two witnesses with opposite counterfactuals. query discriminators now calls for mechanism evidence: confirming P=true again cannot distinguish independent interruption from rain-triggered interruption.

If maintenance material justifies an explicit assumption that power would remain interrupted without rain, add an acceptance constraint {"kind":"equation","variable":"P","allowed":["eP0"]} and select it in the branch. Under this assumption, removing rain alone or power alone leaves shutdown true; jointly removing both makes it false. This does not mean either path has no causal role.

## Correction

If the maintenance source later proves unrelated to this outage, retire/revise that acceptance or assumption. Read stale_ids, query results and graph status. Dependent branch/compute/report records are invalid. Preserve the original outage observation. Remove the invalid constraint from the branch, reassess affected inputs, and solve again. Do not clear a computation flag with review; it cannot restore validity.

Use the existing graph, not a duplicate. Historical get/render --revision REV explains the old conditional answer without presenting it as today's conclusion.

## Future delivery

Introduce future persistence, inventory and replacement-capacity variables with explicit meanings and assumptions, for example S_future=S AND U_persist and L=S_future AND C AND NOT H. A scenario that assumes persistence, inventory shortage and no alternative capacity constrains the baseline world. Intervening H=true recomputes L; the baseline H=false condition must not be reapplied to the intervention. Verification indicators include inventory coverage days and the arrival time of replacement capacity.

## Unavailable source

A failed maintenance lookup creates a probe with unavailable/timeout and the actual coverage limit. It does not establish P=false or refute either mechanism. If the key task is blocked and nothing else is actionable, deliver limited. A scoped archive searched without a match may justify task status exhausted with coverage, while the mechanism gap remains open. State those limits in the answer.
