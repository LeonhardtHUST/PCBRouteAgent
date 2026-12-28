"""Check proposed through-drill edges against saved LCEDA plane copper in mil."""

import math

from shapely import LineString, Point, Polygon, distance

from scripts.lceda_native_sim_geometry import MIL, path_points, require


def _copper(fill, paths):
    """Return solid copper or thermal centre lines with the stroke radius in mil."""
    width = fill["strokeWidth"]
    require(paths and ((fill["fill"] is True and width == 0) or
                       (fill["fill"] is False and 0 < width < math.inf)), "unsupported plane fill")
    require(all(isinstance(p, list) and len(p) >= 4 and "ARC" not in p[-3:] and "CARC" not in p[-3:]
                for p in paths), "incomplete plane path")
    try:
        rings = [path_points(path) for path in paths]
    except (TypeError, IndexError, ArithmeticError) as exc:
        raise ValueError("unsupported plane path") from exc
    # path_points bounds arc sagitta by .02 mil. Subtract it from the measured gap.
    error = .02 if any("ARC" in p or "CARC" in p for p in paths) else 0.
    if fill["fill"]:
        for r in rings:
            require(len(r) >= 4 and math.dist(r[0], r[-1]) < 1e-9, "open plane ring")
            r[-1] = r[0]
        shape = Polygon(rings[0], rings[1:])
        require(shape.is_valid, "invalid plane polygon")
        yield shape, error
    else:
        for r in rings:
            require(len(r) >= 2, "missing thermal stroke")
            shape = LineString(r)
            require(shape.is_valid, "invalid thermal stroke")
            yield shape, width * 5 + error


def check_planes(disk, changes, config):
    """Use the authenticated disk and rules from repair.plan. Apply cuts in memory only."""
    rule, = (r for r in config["Spacing"]["Safe Spacing"].values() if r["isSetDefault"])
    require(rule["unit"] == "mm" and rule["status"] == 1 and rule["row"] == [*rule["column"], "Hole"],
            "unsupported plane rules")
    column = rule["column"].index("Copper/Plane Zone")
    require(disk["POUR"] and disk["POUR"].keys() == disk["POURED"].keys(), "missing plane copper")
    drills = {}
    for key, diameter in changes["drills"].items():
        via = disk["VIA"][key]
        require(via["viaType"] == "NORMAL" and via["netName"] and 0 < diameter < via["viaDiameter"],
                "unsupported drill")
        drills[key] = (Point(via["centerX"], via["centerY"]), diameter / 2, via["netName"])

    patches = {}
    for cut in changes.get("antipads", []):
        index = cut["index"]
        key = cut["pour"], cut["fill"], index
        require(type(index) is int and index >= 0 and key not in patches and (index or cut["path"] is not None),
                "invalid antipad edit")
        patches[key] = cut["path"]

    checks = fills = 0
    nearest = None
    for parent, pour in disk["POUR"].items():
        layer = pour["layerId"]
        require(str(layer) in rule["tables"], "missing plane rule")
        table = rule["tables"][str(layer)]
        required = table["content"][-1][column] / MIL
        require(table["status"] == 1 and 5 <= required < math.inf, "inactive or weak plane clearance")
        children = disk["POURED"][parent]["pourFill"]
        require(children and pour["netName"] and len({f["id"] for f in children}) == len(children),
                "missing or ambiguous plane fill or net")
        keys = [k for k, (_, _, net) in drills.items() if net != pour["netName"]]
        centers = [drills[k][0] for k in keys]
        for fill in children:
            fills += 1
            child = fill["id"]
            paths = list(fill["path"])
            for i in reversed(range(len(paths))):
                key = parent, child, i
                if key in patches:
                    require(fill["fill"] and pour["locked"] is False, "protected plane edit")
                    paths[i] = patches.pop(key)
                    if paths[i] is None:
                        del paths[i]
            for shape, offset in _copper(fill, paths):
                for k, d in zip(keys, distance(shape, centers), strict=True):
                    checks += 1
                    gap = float(d) - drills[k][1] - offset
                    require(gap >= required, f"plane clearance {gap:g} mil for {k} at {child} layer {layer}")
                    if nearest is None or gap < nearest["gapMil"]:
                        nearest = dict(via=k, layer=layer, pour=parent, fill=child, gapMil=gap, requiredMil=required)
    require(not patches, "unmatched antipad edit")
    return dict(drills=len(drills), pours=len(disk["POUR"]), fills=fills, checks=checks, nearest=nearest)
