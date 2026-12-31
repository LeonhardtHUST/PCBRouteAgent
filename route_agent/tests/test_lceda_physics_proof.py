"""Test actual Lean proof when a pinned toolchain is explicitly available."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from route_agent.integrations.lceda.physics_evidence import digest
from route_agent.integrations.lceda.physics_proof import THEORY, THEORY_SHA256, kernel, prove, render, snapshot
from route_agent.tests.test_lceda_physics_evidence import build_fixture


class PhysicsProofTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.policy,self.expected=build_fixture(self.root)

    def test_theory_mirror_is_reviewed_and_unchanged(self):
        path=Path(__file__).resolve().parents[2]/"formal/physics-budget/PhysicsBudget.lean"
        self.assertEqual(THEORY.encode(),path.read_bytes())
        self.assertEqual(digest(path.read_bytes()),THEORY_SHA256)

    def test_exact_ticks_in_pinned_scope(self):
        facts,ticks=snapshot(self.root,self.expected,"b","rippleVpp")
        self.assertEqual(ticks,(4,1,0,0,10))
        self.assertEqual(facts["unit"],"V")
        self.assertEqual(facts["ticksPerUnit"],"100")
        self.assertEqual(facts["candidateIdentity"],self.policy["candidates"]["b"])
        self.assertIn("targetEnvelope ≤ 10",render(ticks))

    def test_unresolved_and_stale_inputs_never_proved(self):
        with self.assertRaisesRegex(ValueError,"unresolved or violated"):
            snapshot(self.root,self.expected,"a","rippleVpp")
        with self.assertRaisesRegex(ValueError,"explicit candidate"):
            snapshot(self.root,self.expected,"b","unmeasured")
        (self.root/"source/snapshot.json").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"stale frozen"):
            snapshot(self.root,self.expected,"b","rippleVpp")

    def test_no_arbitrary_proof_source(self):
        with self.assertRaisesRegex(ValueError,"invalid exact ticks"):
            render((1,1,1,1,"1\n#eval arbitrary"))
        with self.assertRaisesRegex(ValueError,"invalid exact ticks"):
            kernel("arbitrary Lean source",Path("unused"),"0"*64)
        with patch("route_agent.integrations.lceda.physics_proof.THEORY","theorem unrelated : True := True.intro"):
            with self.assertRaisesRegex(ValueError,"reviewed theorem source changed"):
                render((4,1,0,0,10))

    def test_source_change_during_external_check_refuses(self):
        # Integrity control only, not a simulated proof pass: the mutation
        # must hold regardless of what an external process reported.
        def stale(*args):
            (self.root/"alternatives/b/board.bin").write_bytes(b"changed during kernel")
            return {"fake":True}
        with patch("route_agent.integrations.lceda.physics_proof.kernel",stale):
            with self.assertRaisesRegex(ValueError,"stale or changed"):
                prove(self.root,self.expected,"b","rippleVpp","unused","0"*64)

    def test_absent_lean_never_becomes_verified(self):
        with self.assertRaises(OSError):
            prove(self.root,self.expected,"b","rippleVpp",self.root/"absent-lean","0"*64)


@unittest.skipUnless(os.getenv("ROUTEAGENT_TEST_LEAN_BIN") and os.getenv("ROUTEAGENT_TEST_LEAN_SHA256"),
                     "trusted Lean 4.8.0 binary/digest not supplied")
class RealLeanTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.policy,self.expected=build_fixture(self.root)
        self.lean=Path(os.environ["ROUTEAGENT_TEST_LEAN_BIN"])
        self.pin=os.environ["ROUTEAGENT_TEST_LEAN_SHA256"]

    def test_compiled_conditional_reviewed_budget(self):
        result,source=prove(self.root,self.expected,"b","rippleVpp",self.lean,self.pin)
        self.assertEqual(result["verifiedBy"],"Lean-kernel")
        self.assertEqual(result["kernel"]["reportedAxioms"],[])
        self.assertEqual(len(result["kernel"]["checkedTheorems"]),3)
        self.assertEqual(result["certificateSha256"],digest(source.encode()))
        self.assertEqual(result["productionDecision"],"HOLD")
        self.assertIs(result["physicalAcceptance"],False)

    def test_actual_kernel_negative_budget_and_binary_pin(self):
        with self.assertRaisesRegex(ValueError,"Lean kernel rejected"):
            kernel((9,2,0,0,10),self.lean,self.pin)
        with self.assertRaisesRegex(ValueError,"executable digest"):
            kernel((4,1,0,0,10),self.lean,"0"*64)

    def test_actual_cli_receipt_replay(self):
        path=self.root/"certificate.lean"
        receipt_path=self.root/"receipt.json"
        cmd=[sys.executable,"-m","route_agent.integrations.lceda.physics_proof",str(self.root),
             "--expect-policy-sha256",self.expected,"--candidate","b","--metric","rippleVpp",
             "--lean",str(self.lean),"--expect-lean-sha256",self.pin]
        result=subprocess.run(cmd+["--out-lean",str(path)],check=True,capture_output=True,text=True)
        receipt=json.loads(result.stdout)
        self.assertEqual(receipt["certificateSha256"],digest(path.read_bytes()))
        receipt_path.write_text(result.stdout)
        replay=subprocess.run(cmd+["--verify-receipt",str(receipt_path)],check=True,capture_output=True,text=True)
        self.assertEqual(json.loads(replay.stdout),receipt)
        receipt["physicalAcceptance"]=0
        receipt_path.write_text(json.dumps(receipt))
        neg=subprocess.run(cmd+["--verify-receipt",str(receipt_path)],capture_output=True,text=True)
        self.assertNotEqual(neg.returncode,0)
        self.assertEqual(json.loads(neg.stdout)["status"],"HOLD")


if __name__=="__main__":
    unittest.main()
