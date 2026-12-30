# Exact integer model-budget proof

The Agent's physics rank stage (PhysicsRankPolicy@1 / BoardPhysicsObservation@1 /
PhysicsBoundReceipt@1) checks applicable, pinned model evidence and exact uncertainty
intervals before ranking. This separate gate turns an available reviewed upper bound
for **one model metric** into an actual Lean arithmetic certificate.

The theorem in PhysicsBudget.lean proves conditional sequential upper-error
propagation on nonnegative integer ticks. Numerical, input-variation and model-error
premises must be independently justified; the theorem does not establish them.
A continuous/model waveform target must be supplied as an **outward upper envelope**
in the same declared unit, with all premises holding in that tick domain. A
sampled ripple estimate, mesh refinement difference or idealized coupon cannot
silently become such an envelope. No waveform sampling or FEM error theorem is
claimed here. In particular the theorem cannot certify insulation, creepage,
thermal safety, SI/PI measurement or board-level physical validity.

## Concrete certificate and kernel replay

Use a trusted Lean 4.8.0 installation. The CLI receives its independently pinned
executable digest; verify the installation archive and standard-library files
through your distribution process as well (binary hashing alone is not a whole
toolchain integrity check). The cloud verification used the official Linux Lean
4.8.0 release, build df668f00e6c0; the release archive SHA-256 was
c1c6b8c431e0358de4ee75be3a1ced682fb6cedcef63c153adf268d267711a20.

```sh
python -m route_agent.integrations.lceda.physics_proof PRIVATE_RANK_DIR \
  --expect-policy-sha256 REVIEWED_POLICY_SHA256 --candidate b --metric rippleVpp \
  --lean /path/to/lean --expect-lean-sha256 TRUSTED_LEAN_BINARY_SHA256 \
  --out-lean proof.lean > proof-receipt.json
```

The gate first runs the existing physics rank check; requires a candidate whose
declared model budgets are all within reviewed upper bounds; binds actual source,
snapshot, model, condition, alternative geometry, study, observation and review
digests. Quantities are represented exactly as decimal rationals. It finds a
common integer ticks-per-unit denominator (no rounding or resampling, bounded
to 10^18 denominator and 10^36 numerators); refuses any unsupported domain.
A generated Lean theorem decides the concrete integer budget inequality and
uses the fixed theorem to prove that the declared target envelope is below the
limit conditional on the three explicitly named upper-error assumptions.

The verifier invokes the actual fixed-version kernel on **only** fixed
in-repository theory text plus checked integer literals, with no external Lean
source or solver instruction execution. The shipped theory is mirrored exactly
in the Python module for package distribution; a regression checks equality.
Three Lean axiom-dependency checks must report no dependencies on any axioms, and no
unexpected diagnostics may occur. Any unavailable/failed tool, numerical or
provenance discrepancy is HOLD. There is no fallback to a Python verified
flag or a fingerprint alone. Model and source files are checked again after
the external proof. Re-run with --verify-receipt proof-receipt.json to compile
the same theorem and require an equivalent deterministic receipt;
a changed source, study, review, policy or proof receipt cannot be reused.

The result PhysicsArithmeticProof@1 is evidence of one arithmetic, conditional
model-budget statement. No change to the existing routing approval/status:
productionDecision: HOLD and physicalAcceptance: false. It does not itself
establish any engineering premise or replace independent review. A controller
may require this receipt as a gate before calling a candidate *formally proved
within its reviewed model budget*; absent proof support means unknown, not pass.
Connect remains the sole native host writer. A saved/reopened board revision must
obtain newly bound model observations and rerun the certificate before making
any new proof claim.

For audit, the concrete source can also be compiled directly by the trusted Lean
binary. Merely compiling an arbitrary submitted Lean file or observing an
exit-zero process is not certificate verification.
