"""Print a bounded, read-only proposal even when the PNS native binding is absent."""
import argparse
import hashlib
import json
import math
import shutil
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from route_agent.engines.gpuroute import TESTED_VERSION, _status
from route_agent.engines.gpuroute.candidate import nm, proposals, solve


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("board", type=Path)
    ap.add_argument("--project", type=Path, help="associated KiCad project (default: same stem if present)")
    ap.add_argument("--rules", type=Path, help="custom rules (default: project stem if present)")
    ap.add_argument("--net", required=True)
    ap.add_argument("--layer", required=True)
    ap.add_argument("--stack", required=True, nargs="+", help="full copper layer names in top-to-bottom order")
    ap.add_argument("--fence", required=True, nargs=4, metavar=("X1", "Y1", "X2", "Y2"), help="rectangular copper boundary, mm")
    ap.add_argument("--backend", choices=("cpu", "cuda", "hip"), default="cpu")
    ap.add_argument("--timeout", type=float, default=120)
    a = ap.parse_args(argv)
    try:
        if not _status()["solver_ready"]:
            raise ValueError("gpuroute 0.4.8 is required in this Python environment")
        if not a.net or a.layer not in a.stack or len(set(a.stack)) != len(a.stack):
            raise ValueError("nonempty literal net and unambiguous copper layer scope required")
        if not math.isfinite(a.timeout) or a.timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        deadline = time.monotonic() + a.timeout
        with TemporaryDirectory(prefix="routeagent-gpuroute-propose-") as tmp:
            board = Path(tmp) / "snapshot.kicad_pcb"
            pro = a.project or a.board.with_suffix(".kicad_pro")
            rules = a.rules or pro.with_suffix(".kicad_dru")
            frozen = {}
            for source, dest, required in ((a.board, board, True), (pro, board.with_suffix(".kicad_pro"), a.project is not None),
                                           (rules, board.with_suffix(".kicad_dru"), a.rules is not None)):
                if not source.exists() and not required:
                    frozen[dest.suffix] = None
                    continue
                shutil.copyfile(source, dest)
                with dest.open("rb") as f:
                    frozen[dest.suffix] = hashlib.file_digest(f, "sha256").hexdigest()
            s = proposals(solve(board, a.net, a.layer, a.stack, a.backend, deadline), a.net, a.layer, a.fence)
            if time.monotonic() >= deadline:
                raise TimeoutError("request deadline expired")
            print(json.dumps({"schema": "routeagent.gpuroute.proposal.v1", "evidence": "solver-proposal-only",
                              "frozen_input_sha256": frozen, "solver_version": TESTED_VERSION, "backend": a.backend,
                              "net": a.net, "layer": a.layer, "stack": a.stack, "fence_nm": list(map(nm, a.fence)),
                              "segments": [dict(a_nm=p, b_nm=q, width_nm=w) for p, q, w, _ in s]}))
        return 0
    except (ArithmeticError, KeyError, OSError, ValueError, TypeError, RuntimeError) as e:
        print(f"gpuroute: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        # subprocess failures and timeouts must never produce a success object.
        print(f"gpuroute: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
