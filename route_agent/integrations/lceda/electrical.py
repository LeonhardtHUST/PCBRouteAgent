"""Rank added LCEDA copper on a frozen workboard without implicit material values."""
import math

from .constraints import check_reference, hard_reference

FAST = {"highSpeed", "clock", "differential"}
OPTIONS = ("electricalIntent", "fabricationProfile")


def routing_options(data):
    return {key: data[key] for key in OPTIONS if key in data}


def _positive(x):
    return type(x) in (float, int) and 0 < x < 1e100


def _validate_calibration(spec):
    rows = spec.get("impedanceCalibration")
    tolerance = spec.get("impedanceToleranceOhm")
    if (spec["role"] not in {"clock", "highSpeed"} or not _positive(tolerance)
            or not _positive(spec.get("impedanceOhm")) or tolerance >= spec["impedanceOhm"]
            or type(rows) is not list or not rows):
        raise ValueError("expected single-ended impedance calibration and tolerance")
    references, seen = {}, set()
    for row in rows:
        if (type(row) is not dict or set(row) != {"layer", "referenceLayer", "widthMm", "impedanceOhm", "source"}
                or type(row["layer"]) is not int or row["layer"] <= 0
                or type(row["referenceLayer"]) is not int or row["referenceLayer"] not in spec["referenceLayers"]
                or row["referenceLayer"] == row["layer"] or not _positive(row["widthMm"])
                or not _positive(row["impedanceOhm"]) or type(row["source"]) is not str
                or not row["source"] or not row["source"].isprintable() or row["source"].strip() != row["source"]):
            raise ValueError("invalid impedance calibration")
        layer, nm = row["layer"], row["widthMm"] * 1e6
        if (round(nm) <= 0 or abs(nm - round(nm)) > 1e-6 or (layer, round(nm)) in seen
                or references.setdefault(layer, row["referenceLayer"]) != row["referenceLayer"]):
            raise ValueError("ambiguous impedance calibration or non-nm width")
        seen.add((layer, round(nm)))


def validate_intent(intent, nets):
    if (type(intent) is not dict or set(intent) != {"nets"} or type(intent["nets"]) is not dict
            or not intent["nets"] or not intent["nets"].keys() <= set(nets)):
        raise ValueError("invalid electricalIntent target set")
    specs = intent["nets"]
    for name, row in specs.items():
        role = row.get("role") if type(row) is dict else None
        if type(role) is not str or role not in FAST | {"signal", "power", "ground"}:
            raise ValueError("invalid net role")
        required = {"role"}
        if role in FAST or role == "power" or {"referenceNet", "referenceLayers"} & row.keys():
            required.update(("referenceNet", "referenceLayers"))
            ref, ids = row.get("referenceNet"), row.get("referenceLayers")
            if (type(ref) is not str or not ref or ref.strip() != ref or ref == name
                    or type(ids) is not list or not ids or any(type(i) is not int or i <= 0 for i in ids)
                    or len(set(ids)) != len(ids)):
                raise ValueError("invalid reference plane")
        if role in FAST:
            required.update(("impedanceOhm", "delayPsPerMm", "maxDelayPs"))
        if {"impedanceToleranceOhm", "impedanceCalibration"} & row.keys():
            _validate_calibration(row)
            required.update(("impedanceToleranceOhm", "impedanceCalibration"))
        if "maxReturnViaDistanceMm" in row:
            required.update(("maxReturnViaDistanceMm", "referenceNet", "referenceLayers"))
        if role == "differential":
            required.update(("mate", "maxSkewPs"))
            mate = row.get("mate")
            if (type(mate) is not str or mate == name or type(specs.get(mate)) is not dict
                    or specs[mate] != dict(row, mate=name)):
                raise ValueError("expected reciprocal differential targets")
        if role == "power":
            required.update(("voltageV", "rippleV", "stepA", "bandHz", "resistivityOhmM"))
            band = row.get("bandHz")
            if (type(band) is not list or len(band) != 2 or not all(map(_positive, band))
                    or band[0] >= band[1]):
                raise ValueError("invalid PDN band")
        numbers = required - {"role", "referenceNet", "referenceLayers", "mate", "bandHz", "impedanceCalibration"}
        if set(row) != required or any(not _positive(row[k]) for k in numbers):
            raise ValueError("missing, extra or invalid electrical target")
        if role == "power" and row["rippleV"] >= row["voltageV"]:
            raise ValueError("invalid PDN voltage budget")
    return specs


def _covered(line, zone):
    """Cover both round caps and the full trace, including at notches and voids."""
    from shapely import LineString, Polygon

    copper = Polygon(zone["points_nm"], zone.get("holes_nm", ()))
    if not copper.is_valid or copper.is_empty:
        raise ValueError("invalid reference copper")
    axis = LineString([(line["x" + i] * 25400, -line["y" + i] * 25400) for i in ("1", "2")])
    return copper.covers(axis) and copper.boundary.distance(axis) >= line["width"] * 12700


def _reference_areas(geometry, ref, layers, *, require_fill=False):
    """Recognize solid rectangles made from overlapping parallel return tracks."""
    areas = [z for z in geometry.get("zones", []) if z["layer"] in layers and z["net"] == ref]
    if require_fill and any(type(z.get("fillId")) is not str or not z["fillId"].strip() for z in areas):
        raise ValueError("expected frozen reference fill identity")
    if not layers:
        return areas
    groups = {}
    for line in geometry.get("lines", []):
        layer = line["layer"]
        a, b = line["start"], line["end"]
        if layer in layers and line["net"] == ref and a["y"] == b["y"]:
            x, u = sorted((a["x"], b["x"]))
            r = line["width"] / 2
            groups.setdefault((layer, x, u), []).append((a["y"] - r, a["y"] + r))
    for (layer, x, u), spans in groups.items():
        if len(spans) < 2:
            continue
        merged = []
        for lo, hi in sorted(spans):
            if merged and lo < merged[-1][1]:
                y, v, count = merged[-1]
                merged[-1] = y, max(v, hi), count + 1
            else:
                merged.append((lo, hi, 1))
        for y, v, count in merged:
            if count < 2:
                continue
            # Exclude the semicircular end caps. The union within this box
            # is filled copper, even if the editor has no plane primitive.
            areas.append(dict(layer=layer, net=ref, points_nm=[
                [round(i * 1e6), round(j * 1e6)] for i, j in ((x, y), (u, y), (u, v), (x, v))]))
    return areas


def layout_score(plan, geometry):
    """Lower costs are preferable. Length and delay only cover added traces."""
    if plan.get("unit") != "mil":
        raise ValueError("expected LCEDA mil plan")
    specs = validate_intent(geometry["electricalIntent"], geometry["nets"])
    ids = [x["id"] for x in geometry["copper_layers"]]
    thickness = {x["id"]: x["thickness_mm"] for x in geometry.get("stackup", []) if x["type"] == "copper"}
    results = {}
    for name, spec in specs.items():
        role = spec["role"]
        refs = spec.get("referenceLayers", [])
        strict = hard_reference(spec)
        zones = _reference_areas(geometry, spec.get("referenceNet"), refs, require_fill=strict)
        if set(refs) != {z["layer"] for z in zones} or not set(refs) <= set(ids):
            raise ValueError("unproven reference plane")
        if role == "power" and set(ids) != set(thickness):
            raise ValueError("power scoring requires physical copper thickness")
        length = uncovered = squares = resistance = 0.0
        vias = sum(v["net"] == name for v in plan["vias"])
        for line in plan["lines"]:
            if line["net"] != name:
                continue
            layer = line["layer"]
            mm = math.hypot(line["x2"] - line["x1"], line["y2"] - line["y1"]) * 0.0254
            ratio = mm / (line["width"] * 0.0254)
            length += mm
            squares += ratio
            if role == "power":
                resistance += ratio * spec["resistivityOhmM"] * 1000 / thickness[layer]
            if refs and not strict and not any(abs(ids.index(layer) - ids.index(z["layer"])) == 1
                                               and _covered(line, z) for z in zones):
                uncovered += mm
        row = dict(role=role, lengthMm=length, vias=vias, uncoveredMm=uncovered if refs else None)
        # Weights express preferences, never fabrication or solver limits.
        cost = length + vias + 5 * uncovered
        if strict:
            evidence, penalty = check_reference(name, spec, ids, zones, geometry, plan)
            row.update(evidence)
            # Report the excluded intervals separately from proven coverage.
            row["uncoveredMm"] = math.fsum(s["viaClearanceMm"] for s in evidence["sections"])
            cost += penalty + 5 * row["uncoveredMm"]
        if role in FAST:
            delay = length * spec["delayPsPerMm"]
            row.update(addedDelayPs=delay, targetImpedanceOhm=spec["impedanceOhm"])
            cost += 4 * vias + 10 * delay / spec["maxDelayPs"]
        elif role == "power":
            target = spec["rippleV"] / spec["stepA"]
            row.update(targetOhm=target, sumTraceOhm=resistance, bandHz=spec["bandHz"])
            cost += 10 * resistance / target
        elif role == "ground":
            cost += squares
        results[name] = dict(row, cost=cost)
    routed = {line["net"] for line in plan["lines"]}
    for name, spec in specs.items():
        if "mate" in spec and {name, spec["mate"]} <= routed:
            row = results[name]
            skew = abs(row["addedDelayPs"] - results[spec["mate"]]["addedDelayPs"])
            row["addedSkewPs"] = skew
            row["cost"] += 5 * skew / spec["maxSkewPs"]
    return dict(scope="added-copper", simulation=False, perNet=results,
                cost=math.fsum(row["cost"] for row in results.values()))
