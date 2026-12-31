/-!
An exact conditional uncertainty-chain certificate for nonnegative integer
ticks of an electrical model quantity. The caller supplies independently
reviewed upper error bounds and the model budget.

No theorem here establishes FEM convergence, truth of a material model,
the sampling envelope of a waveform, correspondence with actual boards,
or physical safety. To use these ticks for a continuous quantity, the
supplied target must be an outward upper envelope and the assumptions
must hold on that envelope.
-/
namespace PhysicsBudget

theorem upperOfBounds
    (reported numerical inputError modelError budget : Nat)
    (numericalReference variedInputReference targetEnvelope : Nat)
    (numericalOK : numericalReference ≤ reported + numerical)
    (inputOK : variedInputReference ≤ numericalReference + inputError)
    (modelOK : targetEnvelope ≤ variedInputReference + modelError)
    (budgetOK : reported + numerical + inputError + modelError ≤ budget) :
    targetEnvelope ≤ budget := by
  have step2 : variedInputReference ≤ reported + numerical + inputError :=
    Nat.le_trans inputOK (Nat.add_le_add_right numericalOK inputError)
  have step3 : targetEnvelope ≤ reported + numerical + inputError + modelError :=
    Nat.le_trans modelOK (Nat.add_le_add_right step2 modelError)
  exact Nat.le_trans step3 budgetOK

end PhysicsBudget

#print axioms PhysicsBudget.upperOfBounds
