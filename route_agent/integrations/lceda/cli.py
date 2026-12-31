"""Machine-readable offline diagnostics for LCEDA development."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .request import load_request


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="routeagent-lceda")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("check-request", help="check envelope and files only").add_argument("request", type=Path)
    study = actions.add_parser("study", help="evaluate frozen physics candidates offline without editor access",
                               allow_abbrev=False)
    study.add_argument("request", type=Path, help="PhysicsRequest v1 or a trusted set of named studies")
    study.add_argument("--out", required=True, type=Path, help="new private directory for the decision and Connect jobs")
    study.add_argument("--candidates", type=Path, help="named IR copies, defaulting to the unchanged baseline")
    study.add_argument("--mutable-track", action="append", default=[], help="allow this coupon track width to vary")
    study.add_argument("--require-domain", action="append", default=[], help="require hard checks for this domain")
    study.add_argument("--max-calls", type=int, default=1, help="maximum number of physics solves (1–64)")
    run = actions.add_parser("workboard", help="route an isolated KiCad board without editor access")
    run.add_argument("board", type=Path)
    run.add_argument("--pro", required=True, type=Path)
    run.add_argument("--net", required=True)
    run.add_argument("--out", required=True, type=Path)
    for action, flag, help_text in (
        ("plan", "--out", "prepare and route a frozen v1 request in a new directory"),
        ("verify-plan", "--run", "recompute a recorded delta without running the solver"),
    ):
        cmd = actions.add_parser(action, help=help_text)
        cmd.add_argument("request", type=Path)
        cmd.add_argument(flag, required=True, type=Path)
        cmd.add_argument("--via-layer", type=int, help="require a line on this LCEDA copper ID")
        cmd.add_argument("--blind-rule", help="require this named blind via rule with --via-layer")
        cmd.add_argument("--via-chain", nargs=3, metavar=("ENTRY", "BURIED", "EXIT"),
                         help="require three named rule spans on enabled routing layers")
    args = parser.parse_args(argv)
    try:
        if args.action == "check-request":
            req = load_request(args.request)
            req.verify_inputs()
            result = {"status": "checked", **req.identity()}
        elif args.action == "study":
            from .study_cli import run_study_cli

            result = run_study_cli(args)
        elif args.action == "plan":
            from .planning import plan

            result = plan(args.request, args.out, via_layer=args.via_layer, blind_rule=args.blind_rule,
                          via_chain=args.via_chain)
        elif args.action == "verify-plan":
            from .planning import verify_plan

            result = verify_plan(args.request, args.run, via_layer=args.via_layer, blind_rule=args.blind_rule,
                                 via_chain=args.via_chain)
        else:
            from .runner import run_workboard

            result = run_workboard(args.board, args.pro, args.net, args.out)
    except Exception as exc:
        print(json.dumps({"status": "rejected", "reason": str(exc)}))
        return 1
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
