"""Additive multi-net routing on isolated LCEDA workboards."""

from __future__ import annotations

import json
import math
import os
from collections import Counter
from contextlib import closing
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory

from .chain import check_chain, check_pad_order

# Limit attempts as well as successful commits for a finite, reproducible run.
_MAX_EDGES = 128
_MAX_ATTEMPTS = 256
# LCEDA 4.1.128 discarded newly created segments of 0.003–0.066 mil in
# actual write/readback. Keep this conservative writeability floor specific
# to the LCEDA workboard path. Never apply it to copper in the input board.
_MIN_WRITABLE_LINE_MIL = 0.1
_MIN_WRITABLE_LINE_MM = _MIN_WRITABLE_LINE_MIL * 0.0254


class RouteRejected(ValueError):
    """A candidate did not make safe additive progress."""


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
    from pcb_world.lceda.delta import compare_copper

    return compare_copper(before, after, [net], copper_layers=_layer_ids(geometry),
                          blind_vias=geometry["rules"].get("blind_vias"))


def _check_delta(delta, geometry, *, manual=None, chain=None, complete=False):
    from pcb_world.lceda.effective_rules import verify_plan_rules

    if delta["report"]["empty"]:
        raise RouteRejected("empty routing delta")
    if any(math.hypot(line["x2"] - line["x1"], line["y2"] - line["y1"]) < _MIN_WRITABLE_LINE_MIL
           for line in delta["plan"]["lines"]):
        raise RouteRejected("new line shorter than LCEDA writeability floor")
    verify_plan_rules(geometry["rules"], delta["plan"])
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
    from pcb_world.lceda.route_signal import _landings

    if len(path) == 1:
        return ((),)
    first = tuple(_landings(a, b, path, rules))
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


def _route_edge(engine, code, a, path, landings):
    from pcb_world.core import action

    x, y = a["x"], a["y"]
    transitions = []
    for index, layer in enumerate(path):
        if (not engine.start_route(x, y, layer) or engine.get_current_layer() != layer
                or engine.get_current_net_code() != code):
            raise RouteRejected("could not start on the exact target anchor")
        if index == len(path) - 1:
            ok, _ = action.finish(engine, routing_mode=2)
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


def _ordinary(board, project, geometry, route, stage):
    """Complete a multi-pad or previously routed net by bounded walkaround steps."""
    from pcb_world.engine.kicad_engine import KiCadEngine
    from pcb_world.lceda.readback import read_board

    target = route["net"]
    manual = route.get("manualLayer")
    baseline = read_board(board, project, geometry, [target], baseline=False)
    if baseline["padGroups"] < 2 or not baseline["airwires"]:
        raise RouteRejected("target already complete")
    current = board
    used_manual = False
    attempts = 0
    for step in range(_MAX_EDGES):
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
                                     _MAX_ATTEMPTS - attempts + 1))
        for a, b, path, landings in proposals:
            attempts += 1
            if attempts > _MAX_ATTEMPTS:
                raise RouteRejected(f"attempt limit exceeded for {target}")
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
                    transitions = _route_edge(engine, code, a, path, landings)
                    _remove_unwritable_lines(engine, existing_tracks, code)
                    after, _ = _connectivity(engine)
                    _safe_progress(before, after, target)
                    committed = _payload(engine, geometry)
                    delta = _additive_delta(copper, committed, target, geometry)
                    _check_delta(delta, geometry)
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
            try:
                observed = read_board(candidate, project, geometry, [target], baseline=False)
                # Reopening must reproduce the committed native inventory
                # exactly, and must not alter non-target connectivity.
                if (observed["engine"] != baseline["engine"] or observed["otherNets"] != baseline["otherNets"]
                        or (observed["padGroups"], observed["airwires"]) != after[target]
                        or not _additive_delta(committed, observed["copper"], target, geometry)["report"]["empty"]
                        or observed["angles"] != baseline["angles"]):
                    raise RouteRejected("candidate changed on reopen")
                if observed["padGroups"] == 1 and observed["airwires"] == 0:
                    _review_stage(baseline, observed, geometry, route)
                    return candidate
            except ValueError:
                continue
            used_manual = manual_now
            current = candidate
            break
        else:
            raise RouteRejected(f"no additive route for {target}")
    raise RouteRejected(f"step limit exceeded for {target}")


def _review_stage(before, after, geometry, route):
    if before["engine"] != after["engine"] or before["otherNets"] != after["otherNets"]:
        raise RouteRejected("stage changed engine or non-target connectivity")
    if before["padGroups"] < 2 or before["airwires"] < 1 or after["padGroups"] != 1 or after["airwires"]:
        raise RouteRejected("target stage did not complete")
    if before["angles"] != after["angles"] or Counter(after["violations"]) - Counter(before["violations"]):
        raise RouteRejected("stage added DRC or changed angle violations")
    delta = _additive_delta(before["copper"], after["copper"], route["net"], geometry)
    _check_delta(delta, geometry, manual=route.get("manualLayer"), chain=route.get("viaChain"), complete=True)


def route_multi(prepared: dict, board: Path, project: Path, routes: list[dict]) -> Path:
    """Build a fresh cumulative workboard. Publish only when every net completes."""
    from pcb_world.lceda.agent import routing_geometry
    from pcb_world.lceda.readback import read_board
    from pcb_world.lceda.route_signal import route_one

    board, project = Path(board), Path(project)
    geometry = json.loads(Path(prepared["geometry"]).read_bytes())
    if (type(routes) is not list or not 2 <= len(routes) <= 32
            or json.dumps(routes, sort_keys=True) != json.dumps(geometry.get("netRoutes"), sort_keys=True)
            or len({route["net"] for route in routes}) != len(routes)):
        raise ValueError("multi-net authorization mismatch")
    final = board.with_name("routed.kicad_pcb")
    if final.exists():
        raise FileExistsError(final)
    with TemporaryDirectory(dir=board.parent, prefix="multinet-") as directory:
        current = board
        for index, route in enumerate(routes):
            target = route["net"]
            view = routing_geometry(geometry, target)
            stage = Path(directory) / str(index)
            stage.mkdir(mode=0o700)
            if route.get("viaChain") is not None:
                before = read_board(current, project, view, [target], baseline=False)
                next_board = route_one(current, project, geometry, target,
                                       via_chain=route["viaChain"], out=stage / "chain.kicad_pcb")
                after = read_board(Path(next_board), project, view, [target], baseline=False)
                _review_stage(before, after, view, route)
            else:
                # _ordinary independently reopens and reviews each final
                # candidate before returning it, including original copper,
                # non-target connectivity, target intent, DRC and angles.
                next_board = _ordinary(current, project, view, route, stage)
            current = Path(next_board)
        # Publish atomically without clobbering an existing output. The temporary
        # link is removed with the private stage directory, leaving one regular
        # file for the caller's separate final extraction/reopen.
        os.link(current, final)
    return final
