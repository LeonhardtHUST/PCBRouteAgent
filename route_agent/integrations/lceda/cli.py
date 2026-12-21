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
    run = actions.add_parser("workboard", help="route an isolated KiCad board without editor access")
    run.add_argument("board", type=Path)
    run.add_argument("--pro", required=True, type=Path)
    run.add_argument("--net", required=True)
    run.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "check-request":
            req = load_request(args.request)
            req.verify_inputs()
            result = {"status": "checked", "runId": req.run_id, "boardUuid": req.board_uuid,
                      "nets": req.nets, "sourceDigest": req.source_digest, "snapshotDigest": req.snapshot_digest,
                      "schemaVersion": 1}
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
