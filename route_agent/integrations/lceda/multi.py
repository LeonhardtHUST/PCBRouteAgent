"""Additive multi-net routing on isolated LCEDA workboards."""

from __future__ import annotations

import json
import math
import os
from collections import Counter
from contextlib import closing
from heapq import nsmallest
from itertools import chain, islice, product
from pathlib import Path
from tempfile import TemporaryDirectory

from .chain import check_chain, check_pad_order
from .constraints import hard_reference, impedance_error
from .electrical import FAST, _positive, layout_score
from .reviewed import ReviewedFeedback

# Limit attempts as well as successful commits for a finite, reproducible run.
_MAX_EDGES = 128
_MAX_ATTEMPTS = 256
_MAX_BACKTRACKS = 16
_MAX_COMPLETIONS = 4
# Alternate anchors are drawn from the two native copper connectivity
# clusters of a ratline, never from guesses about the deleted route.
_MAX_CLUSTER_EDGES = 4
_MAX_CLUSTER_ANCHORS = 64
_MAX_CLUSTER_PAIRS = 32
_MAX_CLUSTER_PROPOSALS = 96
# LCEDA 4.1.128 discarded newly created segments of 0.003–0.066 mil in
# actual write/readback. Keep this conservative writeability floor specific
# to the LCEDA workboard path. Never apply it to copper in the input board.
_MIN_WRITABLE_LINE_MIL = 0.1
_MIN_WRITABLE_LINE_MM = _MIN_WRITABLE_LINE_MIL * 0.0254


class RouteRejected(ValueError):
    """A candidate did not make safe additive progress."""


class SearchExhausted(RouteRejected):
    """No candidate survived. A different earlier route may free space."""

    def __init__(self, message, corridors=()):
        super().__init__(message)
        self.corridors = corridors


def _corridors(proposals, geometry):
    """Straight ratlines in LCEDA mil, with the preferred path's copper layers."""
    from shapely import LineString, Point

    ids = _layer_ids(geometry)
    result = {}
    for a, b, path, _ in proposals:
        start, end = sorted((p["x"] / .0254, -p["y"] / .0254) for p in (a, b))
        if (start, end) not in result:
            axis = LineString([start, end]) if start != end else Point(start)
            layers = {ids[i - 1] for i in path}
            result[start, end] = axis, layers
    return tuple(result.values())


def _blocked(plan, corridors, geometry):
    """Identify occupied corridors, never treating proximity as a DRC verdict."""
    if not corridors:
        return ()
    from shapely import LineString, Point

    ids = _layer_ids(geometry)
    rules = geometry["rules"]
    margin = (rules["safe_clearance_mm"] + rules["track_width_mm"] / 2) / .0254
    copper = [(LineString([(r["x1"], r["y1"]), (r["x2"], r["y2"])]), {r["layer"]}, r["width"]/2)
              for r in plan["lines"]]
    for v in plan["vias"]:
        i, j = sorted(ids.index(layer) for layer in v["layers"])
        copper.append((Point(v["x"], v["y"]), set(ids[i:j+1]), v["diameter"]/2))
    return tuple((axis, layers) for axis, layers in corridors
                 if any(span & layers and axis.distance(shape) <= radius + margin
                        for shape, span, radius in copper))


def _pressure(plan, corridors, geometry):
    return len(_blocked(plan, corridors, geometry))


def _route_signature(plan):
    """Identify the reviewed addition even when PNS reverses the walk."""
    lines = [(r["net"], r["layer"], r["width"],
              *sorted(((r["x1"], r["y1"]), (r["x2"], r["y2"]))))
             for r in plan["lines"]]
    vias = [(v["net"], tuple(v["layers"]), v["x"], v["y"], v["diameter"], v["drill"],
             v.get("blindRule", "")) for v in plan["vias"]]
    return tuple(sorted(lines)), tuple(sorted(vias))


def _layer_ids(geometry):
    return [row["id"] for row in geometry["copper_layers"]]


def _payload(engine, geometry):
    layers = dict(zip(engine.layer_map.board_layer_order,
                      (row["name"] for row in geometry["copper_layers"]), strict=True))
    return {
        "units": "mm",
        "lines": [
            dict(net=t.net_name, layer=layers[t.layer], width=t.width_mm,
                 startX=t.x1_mm, startY=t.y1_mm, endX=t.x2_mm, endY=t.y2_mm)
            for t in engine.get_tracks()
        ],
        "vias": [
            dict(net=v.net_name, x=v.x_mm, y=v.y_mm, diameter=v.diameter_mm,
                 drill=v.drill_mm, layers=[layers[v.top_layer], layers[v.bottom_layer]])
            for v in engine.get_vias()
        ],
    }


def _connectivity(engine):
    engine.build_connectivity()
    groups = engine.get_pad_groups()
    edges = list(engine.get_ratsnest())
    missing = Counter(edge.net_code for edge in edges)
    return {name: (groups.get(code, 0), missing[code])
            for code, name in engine.get_net_names().items()}, edges


def _safe_progress(before, after, target):
    if before.keys() != after.keys() or target not in before:
        raise RouteRejected("changed workboard network inventory")
    if any(before[name] != after[name] for name in before if name != target):
        raise RouteRejected("non-target connectivity changed")
    old, new = before[target], after[target]
    if new[0] > old[0] or new[1] > old[1] or new == old or new[0] < 1:
        raise RouteRejected("routing attempt made no safe connectivity progress")


def _additive_delta(before, after, net, geometry):
    from .world_api import compare_copper

    delta = compare_copper(before, after, [net], copper_layers=_layer_ids(geometry),
                           blind_vias=geometry["rules"].get("blind_vias"))
    _check_native_line_joins(before["lines"], after["lines"])
    return delta


def _check_native_line_joins(before, after):
    """Reject collinear continuations that LCEDA can merge into existing copper."""

    def line_key(line):
        a = (round(line["startX"] * 1e6), round(line["startY"] * 1e6))
        b = (round(line["endX"] * 1e6), round(line["endY"] * 1e6))
        return line["net"], line["layer"], round(line["width"] * 1e6), min(a, b), max(a, b)

    old = Counter(map(line_key, before))
    added = Counter(map(line_key, after)) - old
    if not added:
        return
    endpoints = {}
    for net, layer, width, a, b in old:
        endpoints.setdefault((net, layer, width, a), []).append(b)
        endpoints.setdefault((net, layer, width, b), []).append(a)
    for net, layer, width, a, b in added:
        for join, end in ((a, b), (b, a)):
            dx, dy = end[0] - join[0], end[1] - join[1]
            for previous in endpoints.get((net, layer, width, join), ()):
                px, py = previous[0] - join[0], previous[1] - join[1]
                if dx * py == dy * px and dx * px + dy * py < 0:
                    raise RouteRejected("native collinear join would replace protected copper")


def check_uniform_rules(geometry, plan):
    """For compact two-layer jobs, match frozen defaults to the nearest nm."""
    rules = geometry["rules"]

    def matches(value, field):
        return round(value * 25400) == round(rules[field] * 1e6)

    if (_layer_ids(geometry) != [1, 2] or rules["routing_layers"] != [1, 2]
            or any(r["layer"] not in (1, 2) or not matches(r["width"], "track_width_mm")
                   for r in plan["lines"])
            or any(v["layers"] != [1, 2] or "blindRule" in v
                   or not matches(v["diameter"], "via_diameter_mm")
                   or not matches(v["drill"], "via_drill_mm") for v in plan["vias"])):
        raise RouteRejected("delta differs from uniform two-layer rules")


def _check_delta(delta, geometry, *, manual=None, chain=None, complete=False):
    from .world_api import verify_plan_rules

    if delta["report"]["empty"]:
        raise RouteRejected("empty routing delta")
    if any(math.hypot(line["x2"] - line["x1"], line["y2"] - line["y1"]) < _MIN_WRITABLE_LINE_MIL
           for line in delta["plan"]["lines"]):
        raise RouteRejected("new line shorter than LCEDA writeability floor")
    if "template" in geometry["rules"]:
        verify_plan_rules(geometry["rules"], delta["plan"])
    else:
        check_uniform_rules(geometry, delta["plan"])
    if complete and manual is not None and not any(row["layer"] == manual for row in delta["plan"]["lines"]):
        raise RouteRejected("authorized inner layer not used")
    if chain is not None:
        report = {**delta["report"], "copperLayers": _layer_ids(geometry)}
        result = {"report": report, "plan": delta["plan"]}
        if check_chain(result, chain) != tuple(geometry["manualLayers"]):
            raise RouteRejected("via chain missed the authorized inner layers")
        check_pad_order(result, chain, geometry)


def _anchor(engine, x, y, board_layer, allowed, preferred, code):
    """Resolve a copper endpoint into a legal human layer and local pad size."""
    pads = [p for p in engine.get_pads()
            if p.net_code == code and math.hypot(p.x_mm - x, p.y_mm - y) < 1e-6]
    try:
        layer = engine.layer_map.board_to_human(board_layer)
    except KeyError:
        # A through-hole pad may legally anchor at any authorized copper layer.
        if not any(p.pad_type == "thru_hole" for p in pads):
            raise RouteRejected("unmapped ratsnest anchor")
        layer = preferred or allowed[0]
    if layer not in allowed:
        if not any(p.pad_type == "thru_hole" for p in pads):
            raise RouteRejected("ratsnest anchor outside authorized layers")
        layer = preferred or allowed[0]
    return dict(x=x, y=y, layer=layer,
                width=max((p.width_mm for p in pads), default=0),
                height=max((p.height_mm for p in pads), default=0))


def _paths(a, b, allowed, preferred, must_use_preferred):
    def compact(layers):
        return tuple(layer for index, layer in enumerate(layers)
                     if not index or layers[index - 1] != layer)

    direct = compact((a["layer"], b["layer"]))
    transitions = [compact((a["layer"], bridge, b["layer"])) for bridge in allowed]
    choices = [direct, *transitions]
    if preferred is not None:
        bridge = compact((a["layer"], preferred, b["layer"]))
        choices = [bridge, direct, *transitions] if must_use_preferred else [direct, bridge, *transitions]
    return tuple(dict.fromkeys(choices))


def _near_cross_layer(a, b):
    # Even when the native engine reports coincident opposite-layer anchors,
    # LCEDA 4.1.128 can retain its airwire unless actual LINE primitives
    # connect the external via to both copper layers.
    return (a["layer"] != b["layer"]
            and math.hypot(a["x"] - b["x"], a["y"] - b["y"]) < _MIN_WRITABLE_LINE_MM)


def _landing_options(a, b, path, rules):
    from .world_api import landing_options

    if len(path) == 1:
        return ((),)
    first = tuple(landing_options(a, b, path, rules))
    candidates = [first]
    dx, dy = b["x"] - a["x"], b["y"] - a["y"]
    distance = math.hypot(dx, dy)
    if len(path) == 3:
        for left, right in ((.2, .8), (.4, .6)):
            candidates.append(tuple((a["x"] + t * dx, a["y"] + t * dy) for t in (left, right)))
    elif len(path) == 2:
        # A very short airwire can be between a pad and existing opposite-layer
        # copper. Sample distinct fanout sites away from the pad in that case.
        reach = (max(math.hypot(p["width"], p["height"]) / 2 for p in (a, b))
                 + rules["via_diameter_mm"] / 2 + rules["safe_clearance_mm"])
        if distance < 2 * reach:
            directions = ((1, 0), (-1, 0), (0, 1), (0, -1),
                          (1, 1), (1, -1), (-1, 1), (-1, -1))
            fanouts = [((point["x"] + u * scale * reach / math.hypot(u, v),
                         point["y"] + v * scale * reach / math.hypot(u, v)),)
                       for scale in (1, 1.5, 2) for point in (a, b) for u, v in directions]
            if _near_cross_layer(a, b):
                candidates = fanouts
            else:
                candidates.extend(fanouts)
        else:
            candidates.extend(((a["x"] + t * dx, a["y"] + t * dy),) for t in (.3, .7))
    return tuple(dict.fromkeys(candidates))


def _route_profiles(evaluate, geometry):
    """Copy next-round hints without granting new nets, layers or process limits."""
    profiles = getattr(evaluate, "route_profiles", {})
    specs = geometry["electricalIntent"]["nets"]
    targets = {r["net"] for r in geometry["netRoutes"] if r.get("viaChain") is None
               and specs.get(r["net"], {}).get("role") in FAST | {"power"}}
    if type(profiles) is not dict or not profiles.keys() <= targets:
        raise ValueError("invalid feedback route profiles")
    rules = geometry.get("rules", {})
    for net, profile in profiles.items():
        if type(profile) is not dict or not profile or profile.keys() - {"widthMm", "maxVias"}:
            raise ValueError("invalid feedback route profile")
        limit = profile.get("maxVias", 0)
        if type(limit) is not int or limit < 0:
            raise ValueError("invalid feedback maxVias")
        if "widthMm" in profile:
            width = profile["widthMm"]
            if not _positive(width):
                raise ValueError("invalid feedback widthMm")
            nm = round(width * 1e6)
            if (nm < 1 or abs(width * 1e6 - nm) > 1e-6
                    or not rules.get("min_track_width_mm", 0) <= width <= rules.get("max_track_width_mm", math.inf)
                    or ("template" not in rules and round(rules.get("track_width_mm", width) * 1e6) != nm)):
                raise ValueError("invalid feedback widthMm")
            spec = specs[net]
            if "impedanceCalibration" in spec and not any(
                    round(row["widthMm"] * 1e6) == nm
                    and impedance_error(spec, row) <= spec["impedanceToleranceOhm"]
                    for row in spec["impedanceCalibration"]):
                raise ValueError("uncalibrated feedback widthMm")
    return {net: profile.copy() for net, profile in profiles.items()}


def _matches_profile(plan, net, profile, used_vias=0):
    width = profile.get("widthMm")
    return ((width is None or all(round(r["width"] * 25400) == round(width * 1e6)
                                  for r in plan["lines"] if r["net"] == net))
            and used_vias + sum(v["net"] == net for v in plan["vias"]) <= profile.get("maxVias", math.inf))


def _width_choices(choices, geometry, spec, width_mm=None):
    """Try exact, in-tolerance process widths, with closest matches first."""
    if "impedanceCalibration" not in spec:
        for choice in choices:
            yield *choice, None if width_mm is None else dict.fromkeys(choice[2], width_mm)
        return
    ids = _layer_ids(geometry)
    widths = []
    rules = geometry["rules"]
    for row in spec["impedanceCalibration"]:
        error = impedance_error(spec, row)
        if (error <= spec["impedanceToleranceOhm"]
                and (width_mm is None or round(width_mm * 1e6) == round(row["widthMm"] * 1e6))
                and rules.get("min_track_width_mm", 0) <= row["widthMm"] <= rules.get("max_track_width_mm", math.inf)):
            widths.append((error, ids.index(row["layer"]) + 1, row["widthMm"]))
    widths.sort()
    for choice in choices:
        available = {layer: [] for layer in choice[2]}
        # Every tuple appears once, when its last (worst-error) width enters
        # the pool. Do not materialize the product ahead of the attempt limit.
        for _, layer, width in widths:
            if layer not in available:
                continue
            available[layer].append(width)
            if all(available.values()):
                pools = [(width,) if k == layer else values for k, values in available.items()]
                for selected in product(*pools):
                    yield *choice, dict(zip(available, selected, strict=True))


def _route_edge(engine, code, a, path, landings, destination=None, *, widths=None):
    from pcb_world.core import action

    x, y = a["x"], a["y"]
    transitions = []
    for index, layer in enumerate(path):
        if (not engine.start_route(x, y, layer) or engine.get_current_layer() != layer
                or engine.get_current_net_code() != code):
            raise RouteRejected("could not start on the exact target anchor")
        if widths is not None:
            engine.set_track_width(widths[layer])
        if index == len(path) - 1:
            if destination is None:
                ok, _ = action.finish(engine, routing_mode=2)
            else:
                # On a net with existing branches, PNS's automatic Finish
                # can choose an anchor already in the starting copper group.
                ok, _ = action.make_line(engine, destination["x"], destination["y"], routing_mode=2)
        else:
            before = Counter(_via_key(via) for via in engine.get_vias())
            ok, _ = action.make_via(engine, *landings[index], routing_mode=2)
            current = Counter(_via_key(via) for via in engine.get_vias())
            new = list((current - before).elements())
            if not ok or before - current or len(new) != 1 or new[0][0] != code:
                raise RouteRejected("failed through-via transition")
            _, x, y, *_ = new[0]
            transitions.append((x, y, layer, path[index + 1]))
        if not ok or engine.is_routing():
            raise RouteRejected("walkaround route failed")
    return transitions


def _via_key(via):
    return (via.net_code, via.x_mm, via.y_mm, via.diameter_mm, via.drill_mm,
            via.top_layer, via.bottom_layer)


def _require_external_links(delta, geometry, transitions, a, b):
    """Prove a real two-sided fanout for an almost coincident cross-layer edge."""
    ids = _layer_ids(geometry)
    rules = geometry["rules"]

    def mil_nm(x, y):
        return round(x * 25400), round(-y * 25400)

    contacts = {(row["layer"], mil_nm(row[x], row[y]))
                for row in delta["plan"]["lines"]
                if math.hypot(row["x2"] - row["x1"], row["y2"] - row["y1"]) >= _MIN_WRITABLE_LINE_MIL
                for x, y in (("x1", "y1"), ("x2", "y2"))}
    vias = {mil_nm(via["x"], via["y"]): via for via in delta["plan"]["vias"]}
    if not transitions or len(transitions) != len(vias):
        raise RouteRejected("missing external fanout vias")
    for x, y, left, right in transitions:
        center = round(x * 1e6), round(y * 1e6)
        via = vias.get(center)
        if via is None or "blindRule" in via:
            raise RouteRejected("missing external through-via")
        for anchor in (a, b):
            reach = max(anchor["width"], anchor["height"]) / 2 + (
                via["diameter"] * 0.0254 / 2 + rules["safe_clearance_mm"])
            if math.hypot(x - anchor["x"], y - anchor["y"]) < reach:
                raise RouteRejected("via inside the pad fanout region")
        if not {(ids[left - 1], center), (ids[right - 1], center)} <= contacts:
            raise RouteRejected("external via lacks writable new trace on both transition layers")


def _track_key(track):
    return (track.net_code, track.layer, track.width_mm,
            *sorted(((track.x1_mm, track.y1_mm), (track.x2_mm, track.y2_mm))))


def _remove_unwritable_lines(engine, previous, code):
    """Remove only this trial's new short segments, then let readback prove it."""
    old = Counter(_track_key(track) for track in previous)
    current = Counter(_track_key(track) for track in engine.get_tracks())
    if old - current:
        raise RouteRejected("candidate changed protected copper before cleanup")
    # Independent seeded IPC processes can reuse generated UUIDs when
    # reopening a cumulative board. Protect the exact geometry multiset, as
    # in the independent delta extractor, rather than assuming UUID uniqueness.
    short = []
    for key, count in (current - old).items():
        net, _, _, a, b = key
        if math.dist(a, b) < _MIN_WRITABLE_LINE_MM:
            if net != code or key in old:
                raise RouteRejected("unwritable segment overlaps protected copper")
            short.extend([key] * count)
    for key in sorted(short):
        tracks = list(engine.get_tracks())
        index = next(i for i, track in enumerate(tracks) if _track_key(track) == key)
        # The native getter and delete-by-index traverse the same track
        # inventory (vias excluded). Verify all surviving geometry and counts
        # immediately in case an indexed deletion was not precisely applied.
        survivors = Counter(_track_key(track) for track in tracks)
        survivors.subtract({key: 1})
        if not engine.delete_track_by_index(index):
            raise RouteRejected("could not remove newly created short segment")
        observed = Counter(_track_key(track) for track in engine.get_tracks())
        if observed != survivors:
            raise RouteRejected("short-segment cleanup changed other copper")


def _proposals(engine, geometry, code, edges, *, manual, already_used):
    ids = _layer_ids(geometry)
    allowed = tuple(ids.index(i) + 1 for i in geometry["rules"]["routing_layers"])
    preferred = ids.index(manual) + 1 if manual is not None else None
    must_use_preferred = preferred is not None and not already_used
    ordered = sorted((e for e in edges if e.net_code == code),
                     key=lambda e: (math.hypot(e.x2_mm - e.x1_mm, e.y2_mm - e.y1_mm),
                                    e.x1_mm, e.y1_mm, e.x2_mm, e.y2_mm),
                     reverse=must_use_preferred)
    for edge in ordered:
        try:
            a = _anchor(engine, edge.x1_mm, edge.y1_mm, edge.layer1, allowed, preferred, code)
            b = _anchor(engine, edge.x2_mm, edge.y2_mm, edge.layer2, allowed, preferred, code)
        except RouteRejected:
            continue
        for start, finish in ((a, b), (b, a)):
            for path in _paths(start, finish, allowed, preferred, must_use_preferred):
                for landings in _landing_options(start, finish, path, geometry["rules"]):
                    yield start, finish, path, landings


def _point_key(x, y, layer):
    return round(x * 1e6), round(y * 1e6), layer


def _target_anchors(engine, code, layer_count):
    """Index actual target-copper endpoints and pad/via centers on their layers."""
    anchors = {}

    def add(x, y, layer, width=0, height=0):
        key = _point_key(x, y, layer)
        anchor = anchors.setdefault(key, dict(x=key[0] / 1e6, y=key[1] / 1e6,
                                               layer=layer, width=0, height=0))
        anchor["width"] = max(anchor["width"], width)
        anchor["height"] = max(anchor["height"], height)

    for track in engine.get_tracks():
        if track.net_code == code:
            layer = engine.layer_map.board_to_human(track.layer)
            add(track.x1_mm, track.y1_mm, layer)
            add(track.x2_mm, track.y2_mm, layer)
    for via in engine.get_vias():
        if via.net_code == code:
            top = engine.layer_map.board_to_human(via.top_layer)
            bottom = engine.layer_map.board_to_human(via.bottom_layer)
            for layer in range(top, bottom + 1):
                add(via.x_mm, via.y_mm, layer)
    for pad in engine.get_pads():
        if pad.net_code != code:
            continue
        layers = (range(1, layer_count + 1) if pad.pad_type == "thru_hole" else
                  (engine.layer_map.board_to_human(pad.layer),))
        for layer in layers:
            add(pad.x_mm, pad.y_mm, layer, pad.width_mm, pad.height_mm)
    return anchors


def _ratline_cluster(engine, x, y, board_layer, allowed, anchors):
    """Resolve the native cluster at a ratline point to proven target copper."""
    try:
        layers = (engine.layer_map.board_to_human(board_layer),)
    except KeyError:
        # KiCad uses -2 for an all-layer endpoint. A ratsnest point need not
        # equal the pad center to the nanometre; use the engine's native
        # point-in-copper lookup and its actual connected anchor coordinates.
        if board_layer != -2:
            return frozenset()
        layers = allowed
    cluster = frozenset()
    for layer in layers:
        points = engine.get_connected_points(x, y, layer)
        observed = frozenset(_point_key(px, py, span) for px, py, span in points)
        if not observed:
            continue
        if observed - anchors.keys() or (cluster and observed != cluster):
            return frozenset()
        cluster = observed
    return cluster


def _distance_squared(a, b):
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2


def _cluster_proposals(engine, geometry, code, edges, *, manual, already_used):
    ids = _layer_ids(geometry)
    allowed = tuple(ids.index(i) + 1 for i in geometry["rules"]["routing_layers"])
    preferred = ids.index(manual) + 1 if manual is not None else None
    must_use = preferred is not None and not already_used
    anchors = _target_anchors(engine, code, len(ids))
    ordered = sorted((e for e in edges if e.net_code == code),
                     key=lambda e: (math.hypot(e.x2_mm - e.x1_mm, e.y2_mm - e.y1_mm),
                                    e.x1_mm, e.y1_mm, e.x2_mm, e.y2_mm),
                     reverse=must_use)
    for edge in ordered[:_MAX_CLUSTER_EDGES]:
        left = _ratline_cluster(engine, edge.x1_mm, edge.y1_mm, edge.layer1, allowed, anchors)
        right = _ratline_cluster(engine, edge.x2_mm, edge.y2_mm, edge.layer2, allowed, anchors)
        if not left or not right or left & right:
            continue
        # Bound the Cartesian product even on a net spanning a large copper
        # area. Keep preferred-layer anchors and those nearest the other end.
        def nearest(cluster, x, y):
            origin = _point_key(x, y, 0)
            return nsmallest(_MAX_CLUSTER_ANCHORS, (p for p in cluster if p[2] in allowed),
                             key=lambda p: (must_use and p[2] != preferred,
                                            _distance_squared(p, origin), p))

        a_points = nearest(left, edge.x2_mm, edge.y2_mm)
        b_points = nearest(right, edge.x1_mm, edge.y1_mm)
        pairs = nsmallest(_MAX_CLUSTER_PAIRS, product(a_points, b_points),
                          key=lambda pair: (must_use and preferred not in (pair[0][2], pair[1][2]),
                                            pair[0][2] != pair[1][2],
                                            _distance_squared(*pair), pair))
        # Try same-layer connections across all candidate pairs before
        # consuming the search budget on vertical transitions.
        for path_length in (1, 2, 3):
            for left_key, right_key in pairs:
                a, b = anchors[left_key], anchors[right_key]
                for start, finish in ((a, b), (b, a)):
                    for path in _paths(start, finish, allowed, preferred, must_use):
                        if len(path) != path_length or (must_use and preferred not in path):
                            continue
                        for landings in _landing_options(start, finish, path, geometry["rules"]):
                            yield start, finish, path, landings


def _choice_key(a, b, path, landings):
    return ((a["x"], a["y"], a["layer"]), (b["x"], b["y"], b["layer"]), path, landings)


def _fallback_choices(board, project, geometry, code, names, connectivity, edges, existing,
                      *, manual, already_used, budget, via_budget=math.inf):
    """Only open the additional search after the existing choices are exhausted."""
    if budget <= 0 or not any(edge.net_code == code for edge in edges):
        return
    from pcb_world.engine.kicad_engine import KiCadEngine

    seen = {_choice_key(a, b, path, landings) for a, b, path, landings in existing}
    choices = []
    with closing(KiCadEngine.for_board_file(str(board), str(project))) as engine:
        actual, current_edges = _connectivity(engine)
        if engine.get_net_names() != names or actual != connectivity:
            raise RouteRejected("connectivity changed before alternate-anchor search")
        for a, b, path, landings in _cluster_proposals(engine, geometry, code, current_edges,
                                                       manual=manual, already_used=already_used):
            if len(landings) > via_budget:
                continue
            key = _choice_key(a, b, path, landings)
            if key in seen:
                continue
            seen.add(key)
            choices.append((a, b, path, landings, b))
            if len(choices) >= min(budget, _MAX_CLUSTER_PROPOSALS):
                break
    yield from choices


def _direct_links(engine, geometry, code, edges, proposals):
    """Look for a nearby same-layer bridge before committing a layer change."""
    if not proposals or len(proposals[0][2]) != 2:
        return
    a, b = proposals[0][:2]
    reach = math.hypot(a["x"]-b["x"], a["y"]-b["y"]) + geometry["rules"]["via_diameter_mm"]
    alternatives = _cluster_proposals(engine, geometry, code, edges, manual=None, already_used=True)
    for start, finish, path, landings in islice(alternatives, _MAX_CLUSTER_PAIRS * 2):
        if len(path) != 1:
            break
        dx, dy = abs(start["x"]-finish["x"]), abs(start["y"]-finish["y"])
        if math.hypot(dx, dy) > reach:
            break
        if min(dx, dy, abs(dx-dy)) < 1e-6:
            yield start, finish, path, landings, finish
            return


def _step_choices(current, project, geometry, target, manual, used_manual, remaining, *, via_budget=math.inf):
    """Keep only the untried proposals and immutable input of one partial step."""
    from pcb_world.engine.kicad_engine import KiCadEngine

    with closing(KiCadEngine.for_board_file(str(current), str(project))) as engine:
        names = engine.get_net_names()
        code, = [code for code, name in names.items() if name == target]
        connectivity, edges = _connectivity(engine)
        if connectivity[target] == (1, 0):
            # Every completed candidate is reviewed immediately after
            # its independent save/reopen. A later open reporting an
            # unexpectedly complete net cannot inherit that proof.
            raise RouteRejected("target connectivity changed across workboard reopen")
        # Generate the deterministic alternatives from the frozen current step.
        proposals = list(islice(_proposals(engine, geometry, code, edges,
                                           manual=manual, already_used=used_manual),
                                 remaining + 1))
        choices = [] if manual is not None and not used_manual else list(
            _direct_links(engine, geometry, code, edges, proposals))
    feasible = proposals
    if via_budget != math.inf:
        # Preserve mandatory-layer priority and each path's alternate sites.
        feasible = [p for p in proposals if len(p[3]) <= via_budget]
        if manual is None or used_manual:
            feasible.sort(key=lambda p: len(p[3]))
    choices.extend((a, b, path, landings, None) for a, b, path, landings in feasible)
    choices.extend((a, b, path, landings, b) for a, b, path, landings in feasible)
    fallback = _fallback_choices(current, project, geometry, code, names, connectivity,
                                 edges, proposals, manual=manual, already_used=used_manual,
                                 budget=remaining - len(choices), via_budget=via_budget)
    return names, code, proposals, chain(choices, fallback)


def _ordinary(board, project, geometry, route, stage, *, paired=None, tried=None, conflicts=(), profile=None):
    """Complete a multi-pad or previously routed net by bounded walkaround steps."""
    from pcb_world.engine.kicad_engine import KiCadEngine

    from .world_api import read_board

    target = route["net"]
    manual = route.get("manualLayer")
    specs = geometry.get("electricalIntent", {}).get("nets", {})
    spec = specs.get(target, {})
    mate = spec.get("mate")

    def accept(best):
        if tried is not None:
            tried.add(_route_signature(best[2]))
        if mate and paired is not None:
            paired[target] = best[2]["lines"]
            if hard_reference(spec):
                paired[target, "vias"] = best[2]["vias"]
        return best[1], best[2]

    baseline = read_board(board, project, geometry, [target], baseline=False)
    if baseline["padGroups"] < 2 or not baseline["airwires"]:
        raise RouteRejected("target already complete")
    current = board
    used_manual = False
    used_vias = 0
    attempts = 0
    partials, resume = [], None
    for step in range(_MAX_EDGES):
        if resume:
            current, used_manual, used_vias, names, code, proposals, alternatives = resume
            resume = None
        else:
            limits = {}
            if profile and "maxVias" in profile:
                limits["via_budget"] = profile["maxVias"] - used_vias
            names, code, proposals, choices = _step_choices(
                current, project, geometry, target, manual, used_manual, _MAX_ATTEMPTS - attempts, **limits)
            alternatives = _width_choices(choices, geometry, spec, (profile or {}).get("widthMm"))
        best = None
        stop = _MAX_ATTEMPTS
        for a, b, path, landings, destination, widths in alternatives:
            if best and attempts >= stop:
                return accept(best)
            attempts += 1
            if attempts > _MAX_ATTEMPTS:
                raise SearchExhausted(f"attempt limit exceeded for {target}", _corridors(proposals, geometry))
            # Each alternative reopens the last accepted private board. Failed
            # fanouts cannot leave a partly committed via or stub in later trials.
            candidate = stage / f"step-{step}-attempt-{attempts}.kicad_pcb"
            with closing(KiCadEngine.for_board_file(str(current), str(project))) as engine:
                current_names = engine.get_net_names()
                if current_names != names:
                    raise RouteRejected("network codes changed across workboard reopen")
                for other in current_names:
                    if other != code:
                        engine.lock_net(other)
                before, _ = _connectivity(engine)
                copper = _payload(engine, geometry)
                existing_tracks = list(engine.get_tracks())
                try:
                    transitions = _route_edge(engine, code, a, path, landings, destination, widths=widths)
                    _remove_unwritable_lines(engine, existing_tracks, code)
                    after, _ = _connectivity(engine)
                    _safe_progress(before, after, target)
                    committed = _payload(engine, geometry)
                    delta = _additive_delta(copper, committed, target, geometry)
                    _check_delta(delta, geometry)
                    if profile and not _matches_profile(delta["plan"], target, profile, used_vias):
                        continue
                    if _near_cross_layer(a, b):
                        _require_external_links(delta, geometry, transitions, a, b)
                    manual_now = used_manual or any(line["layer"] == manual for line in delta["plan"]["lines"])
                    if after[target] == (1, 0) and manual is not None and not manual_now:
                        raise RouteRejected("route missed requested layer")
                except ValueError:
                    continue
                engine.save(str(candidate))
            # A successful PNS edge is still just a candidate. Inspect the
            # actual saved board before protecting it for the next iteration.
            # The final review compares the complete DRC multiset; partial
            # workboards can necessarily move the target's unconnected marker.
            observed = read_board(candidate, project, geometry, [target], baseline=False)
            # Reopening must reproduce the committed native inventory
            # exactly, and must not alter non-target connectivity.
            if (observed["engine"] != baseline["engine"] or observed["otherNets"] != baseline["otherNets"]
                    or (observed["padGroups"], observed["airwires"]) != after[target]
                    or not _additive_delta(committed, observed["copper"], target, geometry)["report"]["empty"]):
                raise RouteRejected("candidate changed on reopen")
            # A new disallowed angle is a bad proposal. Unlike identity
            # drift this is a reason to try another path on the same board.
            if observed["angles"] != baseline["angles"]:
                continue
            try:
                if observed["padGroups"] == 1 and observed["airwires"] == 0:
                    plan = _review_stage(baseline, observed, geometry, route)
                    if profile and not _matches_profile(plan, target, profile):
                        continue
                    if tried and _route_signature(plan) in tried:
                        continue
                    # Keep a reviewed fallback if no route in the same bounded
                    # lookahead clears the previously contested corridors.
                    pressure = _pressure(plan, conflicts, geometry) if conflicts else 0
                    if not pressure and target not in specs:
                        return accept((0, candidate, plan))
                    # Only compare independently reopened completions of this step.
                    candidate_plan = plan
                    if paired and mate in paired:
                        candidate_plan = dict(plan, lines=plan["lines"] + paired[mate])
                        if hard_reference(spec):
                            candidate_plan["vias"] = plan["vias"] + paired[mate, "vias"]
                    cost = layout_score(candidate_plan, geometry)["cost"] if target in specs else 0
                    rank = pressure, cost
                    if best is None:
                        stop = min(stop, attempts + 3)
                    if best is None or rank < best[0]:
                        best = rank, candidate, plan
                    continue
                if hard_reference(spec):
                    partial = _additive_delta(baseline["copper"], observed["copper"], target, geometry)
                    layout_score(partial["plan"], geometry)
            except ValueError:
                continue
            if best:
                continue
            # On a first completion search, try a different earlier edge
            # before disturbing another net. Reuse the same attempt budget.
            if not tried:
                partials.append((current, used_manual, used_vias, names, code, proposals, alternatives))
            used_manual = manual_now
            if profile:
                used_vias += len(delta["plan"]["vias"])
            current = candidate
            break
        else:
            if best:
                return accept(best)
            if not partials:
                raise SearchExhausted(f"no additive route for {target}", _corridors(proposals, geometry))
            resume = partials.pop()
    raise SearchExhausted(f"step limit exceeded for {target}", _corridors(proposals, geometry))


def _review_stage(before, after, geometry, route):
    if before["engine"] != after["engine"] or before["otherNets"] != after["otherNets"]:
        raise RouteRejected("stage changed engine or non-target connectivity")
    if before["padGroups"] < 2 or before["airwires"] < 1 or after["padGroups"] != 1 or after["airwires"]:
        raise RouteRejected("target stage did not complete")
    if before["angles"] != after["angles"] or Counter(after["violations"]) - Counter(before["violations"]):
        raise RouteRejected("stage added DRC or changed angle violations")
    delta = _additive_delta(before["copper"], after["copper"], route["net"], geometry)
    _check_delta(delta, geometry, manual=route.get("manualLayer"), chain=route.get("viaChain"), complete=True)
    return delta["plan"]


def _route_stage(current, project, geometry, route, stage, paired, tried, *, conflicts=(), profile=None):
    from .world_api import read_board, route_one, routing_geometry

    target = route["net"]
    view = routing_geometry(geometry, target)
    spec = geometry.get("electricalIntent", {}).get("nets", {}).get(target, {})
    if route.get("viaChain") is None:
        return _ordinary(current, project, view, route, stage,
                         paired=paired if "mate" in spec else None, tried=tried, conflicts=conflicts,
                         **({"profile": profile} if profile else {}))

    before = read_board(current, project, view, [target], baseline=False)
    candidate = Path(route_one(current, project, geometry, target,
                               via_chain=route["viaChain"], out=stage / "chain.kicad_pcb"))
    after = read_board(candidate, project, view, [target], baseline=False)
    plan = _review_stage(before, after, view, route)
    if hard_reference(spec):
        layout_score(plan, view)
    if "mate" in spec:
        paired[target] = plan["lines"]
        if hard_reference(spec):
            paired[target, "vias"] = plan["vias"]
    return candidate, plan


def _search(directory, board, project, geometry, routes, joint):
    """Replay a suffix from an immutable prefix, never deleting board copper."""
    specs = geometry.get("electricalIntent", {}).get("nets", {})
    # Each path identifies a unique reviewed prefix. Alternatives relative to
    # one prefix are still eligible when a different prefix reaches this net.
    tried, pending, exhausted = {}, {}, set()
    # A new prefix invalidates tried signatures, but the same net can still
    # obstruct a previously blocked ratline. Repeated collisions weigh more.
    conflicts = [[] for _ in routes]
    retries = Counter()
    prefix = []
    priority_net = None
    profiles = {}
    for retry in range(_MAX_BACKTRACKS + 1):
        current, paired = (prefix[-1][0], prefix[-1][2].copy()) if prefix else (board, {})
        start_index = len(prefix)
        restart = None
        try:
            for i in range(start_index, len(routes)):
                stage = directory / f"{i}-{retry}"
                stage.mkdir(mode=0o700)
                seen = tried.setdefault(current, set()) if joint or i+1 < len(routes) else None
                profile = profiles.get(routes[i]["net"])
                current, plan = _route_stage(current, project, geometry, routes[i], stage, paired, seen,
                                             conflicts=conflicts[i], **({"profile": profile} if profile else {}))
                prefix.append((current, plan, paired.copy()))
        except SearchExhausted as failure:
            exhausted.add(current)
            corridors = failure.corridors
            if not pending and not prefix:
                raise
            reason = failure
        else:
            hint = yield current
            if not joint:
                return
            priority_net, requested = hint if isinstance(hint, tuple) else (hint, {})
            if requested != profiles:
                # Older pending prefixes may carry incompatible copper. Rebuild
                # from this completion only, up to the first required change.
                profiles = requested
                pending.clear()
                exhausted.clear()
                for i, (_, plan, _) in enumerate(prefix):
                    net = routes[i]["net"]
                    if net in profiles and not _matches_profile(plan, net, profiles[net]):
                        restart = board if not i else prefix[i-1][0]
                        tried[restart].clear()
                        break
            corridors = ()
            reason = None

        # Exhausting an alternative at its own starting net says nothing
        # about congestion upstream. Keep the pending choices in that case.
        for i, (_, plan, _) in enumerate(prefix if len(prefix) > start_index else ()):
            start = board if not i else prefix[i-1][0]
            if routes[i].get("viaChain") is not None:
                continue
            blocked = _blocked(plan, corridors, geometry)
            conflicts[i].extend(blocked)
            if start in exhausted:
                continue
            role = specs.get(routes[i]["net"], {}).get("role")
            if reason is None and role not in FAST | {"power"}:
                continue
            pressure = len(blocked)
            if start not in pending or pressure > pending[start][0]:
                pending[start] = pressure, prefix[:i]
            if start == restart:
                break
        if not pending or retry == _MAX_BACKTRACKS:
            if reason is not None:
                raise reason
            return
        # Congestion comes first. Rotate retries before breaking ties by
        # feedback, so even a persistent hint cannot monopolize the budget.
        def priority(start):
            pressure, previous = pending[start]
            i = len(previous)
            turns = retries[i] if pressure or priority_net is not None else 0
            return pressure > 0, -turns, pressure, routes[i]["net"] == priority_net, -len(tried[start]), i

        start = restart if restart is not None else max(pending, key=priority)
        _, prefix = pending.pop(start)
        retries[len(prefix)] += 1


def _select(candidates, prepared, geometry, evaluate):
    from .joint import choose, input_digest
    from .world_api import extract_delta

    def extract(path):
        delta = extract_delta(prepared["baseline"], path, prepared["mapping"],
                              [r["net"] for r in geometry["netRoutes"]])
        return delta["plan"]

    paths, plans, seen = {}, {}, set()
    iterative = getattr(evaluate, "iterative", False) is True
    iterations, decision, hint = [], None, None
    profiles = {}
    while len(paths) < _MAX_COMPLETIONS:
        try:
            path = next(candidates) if hint is None else candidates.send(hint)
        except StopIteration:
            break
        except SearchExhausted:
            if not paths:
                raise
            break
        plan = extract(path)
        if any(not _matches_profile(plan, net, profile) for net, profile in profiles.items()):
            raise RouteRejected("extracted copper differs from feedback route profile")
        signature = _route_signature(plan)
        if signature in seen:
            continue
        key = str(len(paths))
        paths[key], plans[key] = path, plan
        seen.add(signature)
        if iterative:
            # Relative bounds can change as the common baseline improves.
            # Bound inputs, the model and absolute utilization must stay fixed.
            previous = decision
            decision = choose(plans, geometry, evaluate=evaluate)
            if "priorityNet" not in decision:
                raise ValueError("feedback mode changed during search")
            if previous is not None:
                if previous["evidence"]["0"]["modelDigest"] != decision["evidence"]["0"]["modelDigest"]:
                    raise ValueError("feedback model changed during search")
                if not previous["inputDigests"].items() <= decision["inputDigests"].items():
                    raise ValueError("feedback inputs changed during search")
                if any(row.get("utilization") != decision["evidence"][name].get("utilization")
                       for name, row in previous["evidence"].items()):
                    raise ValueError("feedback utilization changed during search")
            priority_net = decision["priorityNet"]
            profiles = _route_profiles(evaluate, geometry)
            hint = (priority_net, profiles) if profiles else priority_net
            iterations.append(dict(candidate=key, priorityNet=priority_net, routeProfiles=profiles,
                                   winner=decision["winner"], frontier=decision["frontier"], costs=decision["costs"]))
    if decision is None:
        decision = choose(plans, geometry, evaluate=evaluate)
    else:
        decision["iterations"] = iterations
    if isinstance(evaluate, ReviewedFeedback) and input_digest(decision, geometry) != input_digest(evaluate.decision, geometry):
        raise RouteRejected("reviewed feedback decision changed")
    print(json.dumps(dict(jointRouting=decision), allow_nan=False))
    if decision["winner"] is None:
        domains = "SI/PDN/thermal" if iterative else "SI/PDN"
        raise RouteRejected(f"inconclusive joint {domains} feedback")
    winner = decision["winner"]
    path = paths[winner]
    if evaluate is not None and input_digest(extract(path), geometry) != decision["inputDigests"][winner]:
        raise RouteRejected("selected copper changed during joint evaluation")
    return path


def route_multi(prepared: dict, board: Path, project: Path, routes: list[dict], *, evaluate=None) -> Path:
    """Build a fresh cumulative workboard. Publish only when every net completes."""
    board, project = Path(board), Path(project)
    geometry = json.loads(Path(prepared["geometry"]).read_bytes())
    if (type(routes) is not list or not 2 <= len(routes) <= 32
            or json.dumps(routes, sort_keys=True) != json.dumps(geometry.get("netRoutes"), sort_keys=True)
            or len({route["net"] for route in routes}) != len(routes)):
        raise ValueError("multi-net authorization mismatch")
    if "electricalIntent" in geometry:
        layout_score(dict(unit="mil", lines=[], vias=[]), geometry)
    roles = {spec.get("role") for spec in geometry.get("electricalIntent", {}).get("nets", {}).values()}
    joint = "power" in roles and bool(roles & FAST)
    if evaluate is not None and not callable(evaluate):
        raise ValueError("expected a trusted evaluation callback")
    if evaluate is not None and not joint:
        raise ValueError("joint feedback requires explicit signal and power targets")
    final = board.with_name("routed.kicad_pcb")
    if final.exists():
        raise FileExistsError(final)
    with TemporaryDirectory(dir=board.parent, prefix="multinet-") as directory:
        candidates = _search(Path(directory), board, project, geometry, routes, joint)
        current = _select(candidates, prepared, geometry, evaluate) if joint else next(candidates)
        os.link(current, final)
    return final
