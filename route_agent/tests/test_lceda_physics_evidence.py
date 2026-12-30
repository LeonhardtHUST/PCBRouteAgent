"""Typed model evidence must not be mistaken for a routed/physically safe board."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from route_agent.integrations.lceda.physics_evidence import BASE_FILES, digest, policy_info, rank


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw=json.dumps(data, sort_keys=True, allow_nan=False).encode()
    path.write_bytes(raw)
    return digest(raw)


def build_fixture(root, *, third=False):
    """Synthetic evidence producer, not an external solver or a real review."""
    baseline={}
    for key, rel in BASE_FILES.items():
        p=root/rel
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(("frozen example "+rel).encode())
        baseline[key]=digest(p.read_bytes())
    def condition(k):
        c=dict(kind=k,targetIds=["NET1"],loadSha256="1"*64,boundarySha256="2"*64,portMapSha256="3"*64)
        if k=="frequency":
            c["bandHz"]=[1e6,1e7]
        elif k=="time":
            c["windowS"]=[0,1e-3]
        elif k=="dc":
            c["loadStateSha256"]="4"*64
        else:
            c["thermalBoundarySha256"]="5"*64
        return c
    policy={"schema":"PhysicsRankPolicy@1","baseline":baseline,"metrics":{
        "impedanceErrorOhm":dict(domain="SI",unit="ohm",condition=condition("frequency"),weight=1,maximum=5),
        "rippleVpp":dict(domain="PI",unit="V",condition=condition("time"),weight=1,maximum=.1),
        "voltageDropV":dict(domain="DC",unit="V",condition=condition("dc"),weight=1,maximum=.2),
        "peakTemperatureK":dict(domain="THERMAL",unit="K",condition=condition("thermal"),weight=None,maximum=340)
    },"candidates":{}}
    # Generate candidate-specific study/observation and separate reviewed
    # bounds; then freeze the final policy, which must be pinned separately.
    for name in (("a","b","c") if third else ("a","b")):
        p=root/"alternatives"/name
        p.mkdir(parents=True)
        board=p/"board.bin"
        board.write_bytes(("frozen alternative "+name).encode())
        policy["candidates"][name]=dict(candidateSha256=digest(board.read_bytes()),studySha256="0"*64,
                                        modelSha256="9"*64,observationSha256="0"*64,receiptSha256="0"*64)
    _,_,scope=policy_info(policy)
    for name,row in policy["candidates"].items():
        p=root/"alternatives"/name
        identity=dict(baseline=baseline,candidateSha256=row["candidateSha256"],modelSha256=row["modelSha256"],conditionSha256=scope)
        row["studySha256"]=dump(p/"study.json",dict(schema="BoardPhysicsStudy@1",scope="bounded-board-model",binding=identity,
                                                   parameters={"synthetic":True},unknowns=[]))
        identity["studySha256"]=row["studySha256"]
        values={"a":(1,.09,.1,330),"b":(2,.04,.12,331),"c":(4,.075,.17,332)}[name]
        errors={"a":(.2,.02,.01,2),"b":(.2,.01,.01,2),"c":(.2,.005,.01,2)}[name]
        metrics={k:dict(value=v,unit=m["unit"]) for (k,m),v in zip(policy["metrics"].items(),values,strict=True)}
        row["observationSha256"]=dump(p/"observation.json",dict(schema="BoardPhysicsObservation@1",identity=identity,scope="bounded-board-model",
                                                               metrics=metrics,unknowns=[]))
        bounds={k:dict(unit=m["unit"],numericalAbs=e,inputAbs=0,modelAbs=0) for (k,m),e in zip(policy["metrics"].items(),errors,strict=True)}
        row["receiptSha256"]=dump(p/"receipt.json",dict(schema="PhysicsBoundReceipt@1",identity=identity,observationSha256=row["observationSha256"],
                                                      scope="bounded-board-model",review="independent-applicability-and-error-bounds",bounds=bounds))
    return policy,dump(root/"policy.json",policy)


class PhysicsEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.policy,self.expected=build_fixture(self.root)

    def rerender(self, label, fname, mutate):
        """Rebind actual bytes in the externally pinned policy to exercise semantic gates, not only hash mismatch."""
        p=self.root/"alternatives"/label
        path=p/fname
        obj=json.loads(path.read_bytes())
        mutate(obj)
        h=dump(path,obj)
        row=self.policy["candidates"][label]
        if fname=="observation.json":
            row["observationSha256"]=h
            receipt=json.loads((p/"receipt.json").read_bytes())
            receipt["observationSha256"]=h
            row["receiptSha256"]=dump(p/"receipt.json",receipt)
        elif fname=="receipt.json":
            row["receiptSha256"]=h
        else:
            raise ValueError(fname)
        self.expected=dump(self.root/"policy.json",self.policy)

    def test_power_budget_upper_bound_blocks_cheaper_si(self):
        result=rank(self.root,self.expected)
        self.assertEqual(result["preferredCandidate"],"b")
        self.assertEqual(result["modelBudgets"]["a"]["modelBudget"],"unresolved")
        self.assertEqual(result["modelBudgets"]["a"]["unresolved"],["rippleVpp"])
        self.assertEqual(result["productionDecision"],"HOLD")

    def test_stale_frozen_source_and_candidate(self):
        path=self.root/"source/snapshot.json"
        path.write_bytes(b"new snapshot")
        with self.assertRaisesRegex(ValueError,"stale frozen baseline"):
            rank(self.root,self.expected)
        path.write_bytes(b"frozen example source/snapshot.json")
        (self.root/"alternatives/b/board.bin").write_bytes(b"changed board")
        with self.assertRaisesRegex(ValueError,"stale or changed"):
            rank(self.root,self.expected)

    def test_distinct_model_implementations_are_not_assumed_comparable(self):
        self.policy["candidates"]["b"]["modelSha256"]="f"*64
        self.expected=dump(self.root/"policy.json",self.policy)
        with self.assertRaisesRegex(ValueError,"incomparable model"):
            rank(self.root,self.expected)

    def test_policy_must_be_pinned(self):
        with self.assertRaisesRegex(ValueError,"policy digest"):
            rank(self.root,"f"*64)

    def test_coupon_lean_or_point_observation_cannot_be_board_evidence(self):
        for schema in ("PhysicsObservation@1","FormalProofReceipt@1","SampledBoardObservation@1"):
            with self.subTest(schema=schema):
                self.policy,self.expected=build_fixture(another:=self.root/schema)
                self.root,previous=another,self.root
                self.rerender("a","observation.json",lambda o:o.update(schema=schema))
                with self.assertRaisesRegex(ValueError,"bound board-model"):
                    rank(self.root,self.expected)
                self.root=previous

    def test_condition_hash_scope_unit_unknowns_bound_refused(self):
        original=self.root
        cases=[
            ("observation.json",lambda o:o["identity"].update(conditionSha256="f"*64)),
            ("observation.json",lambda o:o.update(unknowns=["via plating"])),
            ("observation.json",lambda o:o["metrics"]["rippleVpp"].update(unit="mV")),
            ("receipt.json",lambda o:o["bounds"]["rippleVpp"].update(modelAbs=None)),
            ("receipt.json",lambda o:o.update(review="solver-reported-mesh-delta")),
            ("receipt.json",lambda o:o["identity"].update(candidateSha256="f"*64)),
        ]
        for i,(fname,mutation) in enumerate(cases):
            self.root=original/str(i)
            self.policy,self.expected=build_fixture(self.root)
            self.rerender("a",fname,mutation)
            with self.subTest(i=i),self.assertRaises(ValueError):
                rank(self.root,self.expected)
        self.root=original

    def test_no_candidate_and_exact_decimal_boundary(self):
        self.rerender("b","observation.json",lambda o:o["metrics"]["rippleVpp"].update(value=.12))
        result=rank(self.root,self.expected)
        self.assertEqual(result["selectionStatus"],"HOLD")
        self.assertIsNone(result["preferredCandidate"])
        self.assertFalse(result["comparisonResolvedAmongFeasible"])
        self.assertFalse(result["comparisonResolved"])
        self.rerender("a","receipt.json",lambda o:o["bounds"]["rippleVpp"].update(numericalAbs=0))
        p=self.root/"alternatives/a"
        obs=p/"observation.json"
        raw=obs.read_bytes().replace(b'"value": 0.09',b'"value": 0.100000000000000001')
        self.assertNotEqual(raw,obs.read_bytes())
        obs.write_bytes(raw)
        row=self.policy["candidates"]["a"]
        row["observationSha256"]=digest(raw)
        receipt=json.loads((p/"receipt.json").read_bytes())
        receipt["observationSha256"]=row["observationSha256"]
        row["receiptSha256"]=dump(p/"receipt.json",receipt)
        self.expected=dump(self.root/"policy.json",self.policy)
        result=rank(self.root,self.expected)
        self.assertEqual(result["modelBudgets"]["a"]["violated"],["rippleVpp"])

    def test_pessimistic_preference_is_not_proven_dominance(self):
        self.rerender("a","observation.json",lambda o:o["metrics"]["rippleVpp"].update(value=.035))
        r=rank(self.root,self.expected)
        self.assertIsNotNone(r["preferredCandidate"])
        self.assertFalse(r["comparisonResolved"])
        self.assertEqual(r["productionDecision"],"HOLD")

    def test_subset_dominance_does_not_resolve_complete_comparison(self):
        self.root=self.root/"third-alternative"
        self.policy,self.expected=build_fixture(self.root,third=True)
        r=rank(self.root,self.expected)
        self.assertEqual(r["preferredCandidate"],"b")
        self.assertEqual(r["modelBudgets"]["a"]["modelBudget"],"unresolved")
        self.assertEqual(r["independentlyBoundDominance"],["c"])
        self.assertTrue(r["comparisonResolvedAmongFeasible"])
        self.assertFalse(r["comparisonResolved"])
        self.assertEqual(r["productionDecision"],"HOLD")

        # Unlike an unknown-eligibility candidate, a definitely infeasible
        # candidate can be excluded from the scope of the comparison.
        self.rerender("a","observation.json",lambda o:o["metrics"]["rippleVpp"].update(value=.15))
        r=rank(self.root,self.expected)
        self.assertEqual(r["modelBudgets"]["a"]["modelBudget"],"violated")
        self.assertTrue(r["comparisonResolvedAmongFeasible"])
        self.assertTrue(r["comparisonResolved"])
        self.assertEqual(r["productionDecision"],"HOLD")

        # Conversely, if a is shown feasible, it must actually enter the
        # objective comparison; dominance of b over just c no longer suffices.
        self.rerender("a","observation.json",lambda o:o["metrics"]["rippleVpp"].update(value=.05))
        r=rank(self.root,self.expected)
        self.assertEqual(r["modelBudgets"]["a"]["modelBudget"],"within-bounds")
        self.assertFalse(r["comparisonResolvedAmongFeasible"])
        self.assertFalse(r["comparisonResolved"])

    def test_actual_cli_no_write(self):
        before={p.relative_to(self.root).as_posix():digest(p.read_bytes()) for p in self.root.rglob("*") if p.is_file()}
        cmd=[sys.executable,"-m","route_agent.integrations.lceda.cli","rank-physics",str(self.root),"--expect-policy-sha256",self.expected]
        run=subprocess.run(cmd,capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(run.stdout)["preferredCandidate"],"b")
        after={p.relative_to(self.root).as_posix():digest(p.read_bytes()) for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before,after)


if __name__=="__main__":
    unittest.main()
