"""Cross-check Connect's reviewed adder with the Agent's offline KiCad re-extraction."""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", type=Path, default=ROOT.parent / "schematic-harness")
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--host", type=Path, required=True, help="reviewed offline evidence directory")
    parser.add_argument("--reroute", action="store_true", help="also solve from scratch in a temporary directory")
    args = parser.parse_args()
    connect = Path(os.environ.get("LCEDA_CONNECT_ROOT") or ROOT.parent / "lceda-connect").resolve(strict=True)
    world = connect / "modules/pcbworld"
    os.environ.setdefault("PCBWORLD_ROOT", str(world))
    if Path(os.environ["PCBWORLD_ROOT"]).resolve() != world:
        parser.error("expected the paired Connect World")
    sys.path[:0] = [str(ROOT), str(world), str(connect / "integrations/pcbworld-m1")]
    import agent_evidence

    from route_agent.integrations.lceda.candidate_evidence import PINNED_FILES, inspect_candidate
    from route_agent.integrations.lceda.planning import plan, verify_plan
    from route_agent.integrations.lceda.request import parse_object, task_file

    host = args.host.absolute()
    linux = host / "linux"
    # Connect owns the reviewed digest, logical projection and physical pad mapping.
    evidence = parse_object(subprocess.check_output([
        "node", connect / "scripts/verify-adder-route.mjs",
        args.harness / "examples/design-exchange/adder", args.library, host,
        linux / "initial449-pinmap.json", linux / "routed449-pinmap.json",
    ], timeout=90))
    raw = (host / "review.json").read_bytes()
    if (evidence["status"] != "reviewed_adder_connectivity_only" or evidence["writeAuthorization"] is not False
            or hashlib.sha256(raw).hexdigest() != evidence["reviewDigest"]):
        raise ValueError("missing or changed adder review")
    review = parse_object(raw)
    run = linux / "a03" / review["run"]
    controller = task_file(run, "request.json", ".json").read_bytes()
    files = review["files"]
    if hashlib.sha256(controller).hexdigest() != files["request.json"]:
        raise ValueError("controller request changed")
    job = run / "agent"
    checked = inspect_candidate(job, pins={k: files["agent/" + k] for k in PINNED_FILES},
                                controller=parse_object(controller), validate=agent_evidence.validate)
    if any(files["agent/" + k] != v for k, v in checked["digests"].items()):
        raise ValueError("reviewed candidate changed")
    verify_plan(job / "request.json", job)
    if args.reroute:
        original = parse_object((job / "delta.json").read_bytes())
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "fresh"
            fresh = plan(job / "request.json", out)
            verify_plan(job / "request.json", out)
        if fresh["plan"] != original["plan"]:
            raise ValueError("new route differs from the reviewed adder plan")
    print(json.dumps(dict(candidate=checked, reviewDigest=evidence["reviewDigest"],
                          logicalDigest=evidence["logicalDigest"], recomputed=True,
                          matchedNewPlan=True if args.reroute else None, writeAuthorization=False,
                          physicalAcceptance=None)))


if __name__ == "__main__":
    main()
