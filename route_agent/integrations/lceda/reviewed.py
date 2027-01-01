"""Opt-in replay of a separately reviewed, SHA-pinned local feedback report.

This is an operator input to the offline process, never a field accepted
from a board or a controller request. It cannot supply traces or commands.
"""
import hashlib
import os
from pathlib import Path

from .joint import input_digest
from .request import parse_object


class ReviewedFeedback:
    iterative = require_limits = True

    def __init__(self, report, source_digest):
        receipt = report["receipt"]
        self.decision = report["decision"]
        if (receipt["sourceDigest"] != source_digest or receipt["status"] != "verified"
                or receipt["independentReopen"] is not True or receipt["fullBoardConnected"] is not True
                or receipt["reopened"]["drc"] or self.decision["winner"] is None):
            raise ValueError("unverified or infeasible feedback report")

    def __call__(self, plans, geometry):
        steps = self.decision["iterations"]
        if len(plans) > len(steps):
            raise ValueError("unexpected feedback candidate")
        rows = {}
        for key, plan in plans.items():
            row = self.decision["evidence"][key]
            if row["inputDigest"] != input_digest(plan, geometry):
                raise ValueError("reviewed geometry or copper changed")
            rows[key] = row
        step = steps[len(plans)-1]
        self.route_profiles = step["routeProfiles"]
        self.priority_net = step["priorityNet"]
        return rows


def configured(prepared, evaluate):
    path = os.getenv("PCBROUTEAGENT_REVIEWED_FEEDBACK")
    expected = os.getenv("PCBROUTEAGENT_REVIEWED_SHA256")
    if path is None and expected is None:
        return evaluate
    if not path or not expected or not Path(path).is_absolute() or prepared is None or evaluate is not None:
        raise ValueError("expected a single pinned local feedback source")
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("reviewed feedback digest mismatch")
    mapping = parse_object(Path(prepared["mapping"]).read_bytes())
    return ReviewedFeedback(parse_object(raw), mapping["sourceDigest"])
