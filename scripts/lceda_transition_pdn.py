"""Compare a shared return's predicted and reopened antipads at fixed DC electrodes."""
import argparse
import hashlib
import json
import math
from functools import cache
from pathlib import Path

from shapely import Point

from . import lceda_native_returns as native
from . import lceda_plane_resistance as dc
from . import lceda_via_feedback as feedback
from .lceda_coupon_sim import digest, require


def _radius(fill, site):
    """Measure visible signed arcs even where neighboring voids have merged."""
    copper = dc.native.filled_copper([fill])
    radii = []
    for part in fill["pourFill"]:
        if not part["fill"] or part["strokeWidth"]:
            continue
        for path in part["path"]:
            a = complex(*path[:2]) * 10  # native POURED coordinates are in 10 mil
            i = 2
            while i < len(path):
                if path[i] in ("ARC", "CARC"):
                    angle = math.radians(path[i+1])
                    b = complex(*path[i+2:i+4]) * 10
                    center = (a+b)/2 + .5j*(b-a)/math.tan(angle/2)
                    if abs(center-site) < 1e-7:
                        radii.append(abs(a-center))
                    i += 4
                else:
                    i += int(path[i] == "L")
                    b = complex(*path[i:i+2]) * 10
                    i += 2
                a = b
    gap = copper.distance(Point(site.real, site.imag))
    require(radii and max(radii)-min(radii) < 1e-7 and abs(gap-max(radii)) <= native.FILL_ERROR,
            "unverified centered antipad arcs")
    return round(max(radii), 7)


def calibration(disk, config, spec, via_id):
    """Use a same-size, full-land ground via on the same actual supply pours."""
    require(("VIA", via_id) in disk, "missing calibration via")
    via = disk["VIA", via_id]
    proposal = spec["candidate"]
    require(via["netName"] == spec["referenceNet"] == "GND" and via["viaType"] == "NORMAL"
            and via["unusedInnerLayers"] == proposal["unusedInnerLayers"] == []
            and via["viaDiameter"] == proposal["diameterMil"] and via["holeDiameter"] == proposal["drillMil"],
            "different return via template")
    site = complex(via["centerX"], via["centerY"])
    template = dict(Diameter=via["viaDiameter"], diskDrillMil=via["holeDiameter"], unused=[])
    spacing, _, _ = native._rules(disk, config, spec["copperOrder"])
    fills = dc.native.keyed(disk, "POURED")
    radii = {}
    for key in spec["affectedPours"]:
        layer = disk["POUR", key]["layerId"]
        radius = _radius(fills[key], site)
        minimum = native._spacing_to(template, layer, native.ZONE, spacing)
        require(layer not in radii and radius >= minimum, "ambiguous or undersized antipad")
        radii[layer] = radius
    require(radii, "missing supply pours")
    return radii


def _compare(local, window, point, radii, changed=None):
    """Keep both electrode pairs fixed across sites, meshes and readback."""
    require(all(type(radii.get(layer)) in (float, int) and 0 < radii[layer] < math.inf for _, layer, *_ in local.values()),
            "invalid supply antipad")

    def sample(area, quadratic=False):
        # Only identical normalized sheets at identical thickness share a solve.
        @cache
        def solve(sheet, thickness):
            return dc.solve(sheet, thickness, dc.RHO, area, quadratic=quadratic)

        base = feedback._pdn(local, window, solve)
        prediction = feedback._pdn(local, window, solve, cut=(point, radii), baseline=base)
        result = dict(baseline=base, predicted=prediction)
        if changed is not None:
            result["reopened"] = feedback._pdn(changed, window, solve, baseline=base)
        return result

    linear = [sample(area) for area in dc.AREAS]
    quadratic = [sample(area, True) for area in dc.AREAS[:-1]]

    def delta(rows):
        return [r["deltaMicroOhm"][axis] for r in rows for axis in ("x", "y")]

    def difference(a, b):
        return max(abs(x-y) for x, y in zip(delta(a), delta(b), strict=True))

    summary = {}
    for name in linear[-1].keys() - {"baseline"}:
        fine = linear[-1][name]
        summary[name] = dict(worstDeltaMicroOhm=max(delta(fine)),
                             p1MeshChangeMicroOhm=difference(fine, linear[-2][name]),
                             p2MeshChangeMicroOhm=difference(quadratic[-1][name], quadratic[-2][name]),
                             crossDifferenceMicroOhm=difference(fine, quadratic[-1][name]))
    if changed is not None:
        summary["maxPredictionErrorMicroOhm"] = difference(linear[-1]["predicted"], linear[-1]["reopened"])
    return dict(linear=linear, quadratic=quadratic, summary=summary)


def _review(root, proof, spec, via_id=None):
    board, = (root/"project/pcb").glob("*.epcb2")
    saved = board.read_bytes()
    raw = (root/"evidence/reopened.json").read_bytes()
    require(hashlib.sha256(saved).hexdigest() == proof["board"]
            and hashlib.sha256(raw).hexdigest() == proof["snapshot"], "changed source")
    if via_id is None:
        current = feedback.rebind(saved, raw, spec)
        if current["rejectedSites"] != spec["rejectedSites"]:
            # First-fit reviews stop early. Reproduce their exact rejection count too.
            via = spec["candidate"]
            current = native.review(saved, raw, spec["net"], "GND", spec["trialMaxMm"], mate=spec["mate"]["net"],
                                    repour_size=(via["diameterMil"], via["drillMil"]))
        require(current == spec, "stale return review")
    else:
        actual = native.review(saved, raw, spec["net"], "GND", spec["trialMaxMm"], mate=spec["mate"]["net"])
        feedback._confirmed(actual, spec, via_id)
    return json.loads(raw)["rules"]["config"]


def compare(before, review, calibration_via, window_mil, after=None):
    raw = review.read_bytes()
    spec = json.loads(raw)
    center, window = feedback._window(window_mil)
    old, origin, local = dc._read(before, spec, True, center)
    config = _review(before, origin, spec)
    radii = calibration(old[spec["pcb"]], config, spec, calibration_via)
    via = spec["candidate"]
    point = Point(via["xMil"]-center[0], via["yMil"]-center[1])
    report = dict(before=origin, reviewSha256=hashlib.sha256(raw).hexdigest(), candidate=via,
                  pair=[spec["net"], spec["mate"]["net"]], mateDistanceMm=spec["mate"]["distanceMm"],
                  calibrationVia=calibration_via, predictedRadiusMil=radii, windowMil=window_mil,
                  electrodes="Opposite full edges at 1 V and 0 V. Other boundaries insulated.",
                  model="Independent DC sheets, no interlayer current or barrel conductance.",
                  rhoAssumedOhmM=dc.RHO, temperatureAssumedC=20, productPorts=None,
                  finishedThicknessUm=None, operatingTemperatureC=None,
                  loadCurrentA=None, electricalBudgets=None, productAcceptance=None)
    changed = None
    if after is not None:
        new, final, changed = dc._read(after, spec, False, center)
        binding = dc.repoured(old, new, origin, final, raw, after/"evidence")
        config = _review(after, final, spec, binding["viaId"])
        measured = calibration(new[spec["pcb"]], config, spec, binding["viaId"])
        report.update(after=final, binding=binding, reopenedRadiusMil=measured)
    report.update(_compare(local, window, point, radii, changed))
    require(digest(review) == report["reviewSha256"], "changed review")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("before", "review", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--after", type=Path, help="independent reopen of the reviewed single-via repour")
    parser.add_argument("--calibration-via", required=True, help="existing full-land via ID on the same pours")
    parser.add_argument("--window-mil", type=float, nargs=4, required=True, metavar=("X1", "Y1", "X2", "Y2"))
    args = vars(parser.parse_args())
    out = args.pop("out")
    feedback._write(out, compare(**args))
