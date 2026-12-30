"""Run pinned OrthoRoute headless on pre-exported blank ORP; never import copper."""
import argparse
import json
import math
import shutil
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from route_agent.engines.orthoroute import PIN
from route_agent.engines.orthoroute.contract import digest, read, run, validate_input, validate_solution


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("orp",type=Path)
    ap.add_argument("--root",required=True,type=Path,help="clean pinned OrthoRoute source checkout")
    ap.add_argument("--confirm-blank",action="store_true",required=True,help="attest original board has no existing copper/zones/obstacles (ORP may omit them)")
    ap.add_argument("--via-span",action="append",default=[],metavar="LAYER:LAYER",help="allow exact proposal span; not manufacturing approval")
    ap.add_argument("--out-ors",type=Path,help="new output file holding exact raw checked ORS; never overwrite")
    ap.add_argument("--backend",choices=("cpu","gpu"),default="cpu")
    ap.add_argument("--timeout",type=float,default=120)
    ap.add_argument("--max-iterations",type=int,default=40)
    a = ap.parse_args(argv)
    try:
        if not math.isfinite(a.timeout) or a.timeout <= 0:
            raise ValueError("positive finite timeout required")
        end = time.monotonic()+a.timeout
        with TemporaryDirectory(prefix="routeagent-orthoroute-") as tmp:
            p = Path(tmp)
            f = p/"input.ORP"
            shutil.copyfile(a.orp,f)
            c = validate_input(read(f))
            spans = tuple(tuple(s.split(":")) for s in a.via_span)
            for pair in spans:
                if len(pair) != 2 or pair[0] == pair[1] or not set(pair) <= set(c["layers"]):
                    raise ValueError("invalid allowed via span")
            raw = p/"output.ORS"
            checked = validate_solution(run(a.root,f,raw,end-time.monotonic(),a.max_iterations,a.backend),c,spans)
            if time.monotonic() >= end:
                raise TimeoutError("proposal deadline expired")
            result = {"schema":"routeagent.orthoroute.proposal.v1","status":"proposal-only","source_orp_sha256":digest(f),"source_ors_sha256":digest(raw),
                      "upstream_commit":PIN,"backend_requested":a.backend,"layers":c["layers"],"bounds_nm":c["box"],"rule_dimensions_nm":c["dims"],**checked}
            if a.out_ors is not None:
                with a.out_ors.open("xb") as target,raw.open("rb") as source:
                    shutil.copyfileobj(source,target)
            print(json.dumps(result))
        return 0
    except Exception as e:
        print(f"OrthoRoute HOLD: {type(e).__name__}: {e}",file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
