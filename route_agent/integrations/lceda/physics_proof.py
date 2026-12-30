"""Replay an exact conditional Lean budget proof for one immutable model observation.

Only the fixed in-repository theorem and validated integer literals are compiled.
Never execute a submitted Lean source, infer solver correctness, or write a board.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .physics_evidence import _load, digest, file_digest, number, policy_info, rank, require, sha
from .request import parse_object

# Byte-identical mirror of formal/physics-budget/PhysicsBudget.lean. Keeping
# it embedded permits wheel users to replay without loading arbitrary code.
THEORY = r"""/-!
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
"""
THEORY_SHA256 = "3560a108f677ed5b1a22b248da053f5250da5eeb7363bae7232343911d45cd02"
_VERSION = re.compile(r"^Lean \(version 4\.8\.0, .*\)$")
_NAMES = ("PhysicsBudget.upperOfBounds", "PhysicsBudget.reviewedBudget", "PhysicsBudget.reviewedCertificate")
_COMPONENTS = ("numericalAbs", "inputAbs", "modelAbs")
_TIMEOUT = 20


def snapshot(root, expected_policy, candidate, metric):
    """Independently check source identity/receipt applicability before exact arithmetic."""
    root=Path(root).resolve(strict=True)
    r = rank(root, expected_policy)
    ps,p = _load(root,"policy.json")
    require(ps == expected_policy,"changed policy")
    _,limits,condition = policy_info(p)
    require(candidate in p["candidates"] and metric in limits,"explicit candidate and hard model budget required")
    require(r["modelBudgets"][candidate]["modelBudget"] == "within-bounds","candidate model budget unresolved or violated")
    row=p["candidates"][candidate]
    prefix=f"alternatives/{candidate}/"
    osha,obs=_load(root,prefix+"observation.json")
    bsha,bounds=_load(root,prefix+"receipt.json")
    require((osha,bsha)==(row["observationSha256"],row["receiptSha256"]),"changed observation or bound review")
    q=number(obs["metrics"][metric]["value"])
    errs=[number(bounds["bounds"][metric][k]) for k in _COMPONENTS]
    limit=limits[metric]
    values=(q,*errs,limit)
    denominator=math.lcm(*(v.denominator for v in values))
    require(0 < denominator <= 10**18,"exact tick denominator exceeds supported proof domain")
    ticks=tuple(v.numerator*(denominator//v.denominator) for v in values)
    require(all(0 <= tick <= 10**36 for tick in ticks),"tick numerator exceeds supported proof domain")
    require(sum(ticks[:4])<=ticks[4],"budget crossing")
    return {"policySha256":ps,"conditionSha256":condition,"baseline":p["baseline"],"candidate":candidate,
            "candidateIdentity":row,"metric":metric,"unit":p["metrics"][metric]["unit"],"ticksPerUnit":str(denominator),
            "ticks":dict(zip(("reported",*_COMPONENTS,"budget"),map(str,ticks),strict=True))},ticks


def render(ticks):
    """Render only integer literals. The caller must not inject theorem/source strings."""
    require(type(ticks) is tuple and len(ticks)==5 and all(type(x) is int and 0<=x<=10**36 for x in ticks),"invalid exact ticks")
    require(digest(THEORY.encode())==THEORY_SHA256,"reviewed theorem source changed")
    q,n,i,m,b=ticks
    return THEORY+f"""
namespace PhysicsBudget

theorem reviewedBudget :
    ({q} : Nat) + {n} + {i} + {m} ≤ {b} := by decide

theorem reviewedCertificate
    (numericalReference variedInputReference targetEnvelope : Nat)
    (numericalOK : numericalReference ≤ {q} + {n})
    (inputOK : variedInputReference ≤ numericalReference + {i})
    (modelOK : targetEnvelope ≤ variedInputReference + {m}) :
    targetEnvelope ≤ {b} :=
  upperOfBounds {q} {n} {i} {m} {b}
    numericalReference variedInputReference targetEnvelope
    numericalOK inputOK modelOK reviewedBudget

end PhysicsBudget

#print axioms PhysicsBudget.reviewedBudget
#print axioms PhysicsBudget.reviewedCertificate
"""


def _lean_env():
    return {k:v for k,v in os.environ.items() if k not in {"LEAN_PATH","LEAN_SRC_PATH","LEAN_SYSROOT","ELAN_TOOLCHAIN"}}


def kernel(ticks, executable, expect_lean_sha):
    """Actual Lean kernel compile of fixed generated text; never accept arbitrary source."""
    source=render(ticks)
    executable=Path(executable).resolve(strict=True)
    actual_sha=file_digest(executable)
    require(actual_sha==sha(expect_lean_sha),"Lean executable digest mismatch")
    env=_lean_env()
    r=subprocess.run([str(executable),"--version"],env=env,capture_output=True,text=True,timeout=5,check=True)
    version=r.stdout.strip()
    require(bool(_VERSION.fullmatch(version)),"Lean version must be 4.8.0")
    with TemporaryDirectory(prefix="physics-budget-proof-") as tmp:
        f=Path(tmp)/"Certificate.lean"
        f.write_bytes(source.encode("utf-8"))
        # source is produced only by render; no imported submitted Lean file,
        # solver commands, arbitrary theorem statements or sorry shortcuts.
        out=subprocess.run([str(executable),str(f)],cwd=tmp,env=env,capture_output=True,text=True,timeout=_TIMEOUT)
    if out.returncode:
        # retain compact useful diagnostics for a rejected concrete proof
        raise ValueError("Lean kernel rejected generated certificate: "+(out.stdout+out.stderr).strip()[-1500:])
    expected={f"'{n}' does not depend on any axioms" for n in _NAMES}
    lines=out.stdout.strip().splitlines()
    require(not out.stderr.strip() and len(lines)==len(expected) and set(lines)==expected,
            "unexpected Lean diagnostics or theorem axioms")
    require(file_digest(executable)==actual_sha,"Lean executable changed during replay")
    return {"version":version,"executableSha256":actual_sha,"checkedTheorems":list(_NAMES),"reportedAxioms":[]}


def prove(root, policy_sha, candidate, metric, lean_bin, lean_sha):
    facts,ticks=snapshot(root,policy_sha,candidate,metric)
    source=render(ticks)
    evidence=kernel(ticks,lean_bin,lean_sha)
    # Re-read the frozen policy, study, observations and all baseline files
    # after the external Lean computation; don't carry proof to another board.
    require(snapshot(root,policy_sha,candidate,metric)==(facts,ticks),"stale evidence after proof replay")
    receipt={"schema":"PhysicsArithmeticProof@1","status":"proved-conditional-model-budget","scope":"conditional-exact-integer-model-envelope",
             "verifiedBy":"Lean-kernel","theorySha256":THEORY_SHA256,"certificateSha256":hashlib.sha256(source.encode()).hexdigest(),
             "binding":facts,"kernel":evidence,"conditionalAssumptions":[
                 "All quantities are exact nonnegative integer ticks in the declared unit; a continuous target must use an outward upper envelope.",
                 "Numerical reference <= reported + reviewed numerical absolute upper error.",
                 "Varied-input reference <= numerical reference + reviewed input absolute upper error.",
                 "Model target envelope <= varied-input reference + reviewed model absolute upper error."
             ],"proved":"Under these assumptions the target envelope does not exceed the pinned model budget.",
             "physicalAcceptance":False,"productionDecision":"HOLD"}
    return receipt,source


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("directory",type=Path)
    ap.add_argument("--expect-policy-sha256",required=True)
    ap.add_argument("--candidate",required=True)
    ap.add_argument("--metric",required=True)
    ap.add_argument("--lean",required=True,type=Path)
    ap.add_argument("--expect-lean-sha256",required=True)
    ap.add_argument("--out-lean",type=Path,help="optional new auditable Lean source; never overwrite")
    ap.add_argument("--verify-receipt",type=Path,help="replay and require exact prior receipt; never execute submitted code")
    args=ap.parse_args(argv)
    try:
        receipt,source=prove(args.directory,args.expect_policy_sha256,args.candidate,args.metric,args.lean,args.expect_lean_sha256)
        if args.verify_receipt:
            with args.verify_receipt.open("rb") as stream:
                raw=stream.read(1024*1024+1)
            require(len(raw)<=1024*1024,"proof receipt exceeds supported size")
            require(json.dumps(parse_object(raw),sort_keys=True,allow_nan=False)==json.dumps(receipt,sort_keys=True,allow_nan=False),"prior proof receipt differs")
        if args.out_lean:
            with args.out_lean.open("xb") as stream:
                stream.write(source.encode())
        print(json.dumps(receipt,allow_nan=False))
        return 0
    except (OSError,ValueError,TypeError,KeyError,ArithmeticError,subprocess.SubprocessError) as e:
        print(json.dumps({"schema":"PhysicsArithmeticProof@1","status":"HOLD","reason":str(e),"productionDecision":"HOLD"}))
        return 1


if __name__=="__main__":
    sys.exit(main())
