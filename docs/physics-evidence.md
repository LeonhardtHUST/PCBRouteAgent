# Board-model observations, scoped comparison and conservative budgets

## What existed before this candidate

- `route_agent/integrations/lceda/electrical.py:layout_score` ranks added-copper estimates (length, linear delay, trace resistance and reference coverage); its result is explicitly `simulation=False`. It is not full-net frequency, ripple, temperature or voltage withstand evidence.
- `feedback.py:optimize` already implements hard limits, Pareto dominance and preference weighting. It consumes point costs, checks finiteness, and does not know physical domains or uncertainty.
- `scripts/lceda_optimize.py` binds specific pair/via candidates to saved/reopened snapshots and uses coarse/fine field/PEEC/PDN data. Its less favourable discretization is explicitly **not** an error bound. That script's existing ranking and budgets are model-specific heuristics, not formal physical acceptance.
- The prior Connect `modules/pcbphysics` coupon emits `PhysicsObservation@1` scoped to ideal studies, always with `productionDecision: HOLD`; replay only checks numerical reproducibility. Connect's Lean grid/slot pilot proves its narrow model and is not a proof of a PCB or solver.

This patch adds a separate *read-only* gate using the existing optimizer. It does not replace the above heuristics, physics solver, MCP, geometry writer, Lean kernel or native host acceptance.

## Command and file layout

```sh
routeagent-lceda rank-physics PRIVATE_RANK_DIR --expect-policy-sha256 REVIEWED_POLICY_SHA256
```

Use an immutable private directory prepared by the controller; this command neither edits it nor contacts an editor. On HOLD it exits nonzero; successful stdout identifies only **a model-based preference**. Never compute and trust an expected policy hash from a file provided only by the solver. A trusted controller/reviewer pins that hash independently after validating model applicability, assumptions and rigorous error bounds. Hashes establish byte identity, not the reliability, authentication or correctness of a reviewer. This gate checks neither theorem truth nor field-solver accuracy.

```
PRIVATE_RANK_DIR/
  policy.json
  source/{board.bin,snapshot.json,rules.json,stackup.json,electrical-intent.json,fabrication.json}
  alternatives/ID/{board.bin,study.json,observation.json,receipt.json}
```

The board files contain exact frozen geometry bytes admitted by the existing controller; the .bin suffix is transport-neutral. Preserve the actual native geometry separately. The source sidecars contain real rule, stackup/material, electrical intent and fabrication assumptions, not default placeholders. The controller must take a **fresh** snapshot after each accepted board revision, replace the source bindings and generate a new policy; a stale but internally consistent historical folder is not an active board check. Exact raw file SHA-256 values bind all source bytes, each candidate and study, each observation and independently reviewed receipt. The directory must not be edited concurrently; the command validates bytes again before ranking, but file hashing cannot lock a live project.

## Strict model evidence contract

See the paired fixture builder in `route_agent/tests/test_lceda_physics_evidence.py` for executable sample generation. The fixture is synthetic, deliberately not an actual solver, measurement or accepted design.

- `PhysicsRankPolicy@1`: baseline file identities; metric-specific domain, SI unit, comparable typed conditions (ordered targets/ports, frequency sweep or time window, load state and boundary digests), positive preference weight and/or max permitted model metric; candidate-specific board, study, common model implementation/assumption identity, observation and receipt hashes.
- `BoardPhysicsStudy@1`: bound source, candidate, same model and comparison-condition digest, explicitly supplied model parameters and zero unresolved inputs. Conditions digest uses deterministic sorted ASCII JSON of validated domain/unit/condition entries, encoding decimal endpoints as [numerator, denominator] string pairs to preserve exact numerical values.
- `BoardPhysicsObservation@1`: same immutable source, candidate, study and model identities, exact units and finite nonnegative values, explicit `bounded-board-model` scope, zero unresolved applicability. Do not relabel existing coupon or sample-only output as this schema.
- `PhysicsBoundReceipt@1`: separate pinned artifact from an independent applicability and error-bound reviewer; same identity, exact raw observation hash and per-metric additive absolute worst-case bounds for numerical, input and model uncertainty. A refinement difference, convergence flag or proof unrelated to the modeled quantity is insufficient. Unknown/estimated errors must not be replaced by zero. These fields are not signed attestations; cryptographic attestation and proof replay are separate trust decisions.

Covered lower-is-better model objectives include impedance **error** (ohm), insertion loss (dB), crosstalk magnitude, skew (s), PDN impedance (ohm), ripple peak-to-peak (V), DC voltage drop (V), current density (A/m²), peak temperature (K). They are not interchangeable. Each named objective is one reviewed worst-case aggregate within the explicitly scoped target conditions; this adapter does not aggregate or extrapolate raw samples itself. A negative dB transmission reading must be transformed by the reviewed producer into positive insertion loss if that is the selected cost; a mixed-mode scattering term cannot be synthesized without the correct multiport data. A sample peak-to-peak value cannot stand for the true waveform bound across the requested window without validated sampling/model evidence.

## Decisions and uncertainty

For nonnegative model quantity `q` with reviewed absolute uncertainty components, form closed interval `[max(0,q−e), q+e]`, where `e` is the sum of the three upper error bounds. The comparisons use exact decimal rationals; output endpoints are rounded outward. A proposed maximum hard model budget is definitely violated if the lower endpoint exceeds it, unresolved if the interval straddles it, and within model bounds only if the upper endpoint is at or below it. Unresolved or violated candidates never enter the Pareto preference stage. There is no numerical default or price-style imputation for missing evidence. Rank conservatively by upper endpoints using the existing Pareto/weighted-normalized-regret optimizer. Distinguish that preference from robust superiority:

- `comparisonResolvedAmongFeasible` requires at least two candidates within all hard model budgets and the preferred design's upper objective endpoints to dominate every other such candidate's lower endpoints, with at least one strict objective improvement for each.
- `comparisonResolved` additionally requires that hard-budget eligibility is resolved for the complete examined candidate set. An alternative is excluded definitively if it violates any hard model budget. An alternative whose eligibility is unresolved may ultimately be feasible and superior; it prevents an overall resolved comparison even when the feasible subset has a robust winner. With fewer than two feasible candidates both fields are false. Neither field grants production permission. `preferredCandidate` remains the conditional model preference among conservatively feasible candidates; `independentlyBoundDominance` names only other such candidates.

## Remaining engineering gates

Actual PCB constraints, including voltage insulation/creepage/clearance, fault behavior, copper and contact heating, real thermal boundaries, switch transients, real SI/PI, solver mesh validation, uncertainty bounds over parameter tolerances, host-open netlist/DRC and prototype measurement, remain separate. Even when all model budgets are within bounds, `productionDecision` is always `HOLD`. A Lean proof can support a particular formally stated bound only after its assumptions, theorem identity, exact input and evidence scope are independently verified; this adapter never accepts a bare proof pass. Existing one-writer boundary remains Connect. Unsupported model/tool evidence remains diagnostic, and the controller must request re-simulation or physical review rather than treat this rank as approval.
