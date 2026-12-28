"""Propose a constant-gap paired detour on an independently reopened native PCB."""

import argparse
import hashlib
import json
from pathlib import Path

from route_agent.integrations.lceda.coupled import plan_coupled

from .lceda_pair_repair import _propose


def propose(saved, snapshot, net, mate, reference, *, max_skew_mm=.00001, **options):
    return _propose(plan_coupled, saved, snapshot, net, mate, reference, **options, max_skew_mm=max_skew_mm)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("saved", "reopened", "out"):
        parser.add_argument("--"+name, required=True, type=Path)
    for name in ("net", "mate", "reference", "line", "mate-line"):
        parser.add_argument("--"+name, required=True)
    parser.add_argument("--start-mil", dest="start", type=float, required=True,
                        help="lower axial coordinate of the first trace's shifted straight segment")
    parser.add_argument("--end-mil", dest="end", type=float, required=True, help="upper axial coordinate")
    parser.add_argument("--offset-mil", dest="offset", type=float, required=True,
                        help="signed transverse shift before automatic length matching")
    parser.add_argument("--gap-mil", dest="gap", type=float, required=True, help="original edge-to-edge spacing")
    parser.add_argument("--margin-mil", dest="margin", type=float, required=True, help="reference margin beyond track edge")
    parser.add_argument("--max-skew-mm", type=float, default=.00001, help="maximum total length difference")
    args = vars(parser.parse_args())
    out = args.pop("out")
    request, evidence = propose(args.pop("saved").read_bytes(), args.pop("reopened").read_bytes(), **args)
    with out.open("x") as stream:
        json.dump(request, stream, allow_nan=False, sort_keys=True)
    print(json.dumps(dict(evidence, request=hashlib.sha256(out.read_bytes()).hexdigest()), allow_nan=False, indent=2))
