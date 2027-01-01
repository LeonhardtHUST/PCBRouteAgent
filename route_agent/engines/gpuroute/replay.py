"""Existing PCBWorld/PNS owns copper and every checkpoint. The solver emits data, never edits it."""
from __future__ import annotations

import math
import shutil
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from route_agent.core.types import MODE_WALKAROUND
from route_agent.engines.gpuroute.candidate import check_saved_delta, nm, proposals, records, solve


def _markers(driver):
    return Counter((v.kind, v.severity, v.layer, nm(v.x_mm), nm(v.y_mm), tuple(sorted(v.net_names)), v.message)
                   for v in driver.run_drc(None) if not v.unconnected)


def _anchors(driver, code, layer):
    a = {(nm(p.x_mm), nm(p.y_mm)) for p in driver.pads() if p.net_code == code and layer in p.layers}
    for t in driver.tracks():
        if t.net_code == code and t.layer == layer:
            a.update(((nm(t.x1_mm), nm(t.y1_mm)), (nm(t.x2_mm), nm(t.y2_mm))))
    return a


def execute(driver, request, solver=solve):
    if driver.is_routing():
        raise ValueError("open PNS route")
    codes = [n.net_code for n in request.nets]
    names, layers = driver.nets(), driver.layer_names()
    if (not codes or len(codes) != len(set(codes)) or set(codes) & set(request.protected)
        or any(type(c) is not int or c <= 0 or not names.get(c) for c in codes)):
        raise ValueError("missing, unknown, duplicate or protected net")
    if any(n.requires_stage_guidance for n in request.nets):
        raise ValueError("hard stage corridor or required transition: use the hop executor")
    if not math.isfinite(request.timeout_s) or request.timeout_s <= 0:
        raise ValueError("invalid request deadline")
    deadline = time.monotonic() + request.timeout_s
    def budget():
        if time.monotonic() >= deadline:
            raise TimeoutError("request deadline expired")
    driver.refresh_connectivity()
    before_groups = dict(driver.pad_groups())
    if any(code not in before_groups for code in codes):
        raise ValueError("missing target connectivity evidence")
    old_drc = _markers(driver)
    with TemporaryDirectory(prefix="routeagent-gpuroute-") as tmp:
        for i, req in enumerate(request.nets):
            budget()
            code, name = req.net_code, names[req.net_code]
            allowed = layers if req.layers is None else req.layers
            if not allowed or not set(allowed) <= set(layers) or list(names.values()).count(name) != 1:
                raise ValueError("unknown/empty layer scope or ambiguous net name")
            if driver.pad_groups().get(code) == 1:
                continue
            # First layer only; all segments and their full widths are independently checked.
            layer = allowed[0]
            work = Path(tmp) / str(i)
            work.mkdir()
            board = work / "snapshot.kicad_pcb"
            driver.save(str(board))
            pro = Path(driver._project_path) if driver._project_path else None
            if pro is not None:
                if not pro.is_file():
                    raise ValueError("specified project/rule context missing")
                shutil.copyfile(pro, board.with_suffix(".kicad_pro"))
            dru = (pro or Path(driver._board_path)).with_suffix(".kicad_dru")
            if dru.is_file():
                shutil.copyfile(dru, board.with_suffix(".kicad_dru"))
            before = records(board)
            proposed = proposals(solver(board, name, layer, layers, driver.backend, deadline), name, layer, req.fence)
            budget()
            if not driver.select_net(code)["ok"]:
                raise ValueError("PNS could not select net")
            try:
                available = _anchors(driver, code, layer)
                pending = list(proposed)
                while pending:
                    budget()
                    for j, (a, b, width, _) in enumerate(pending):
                        if a in available or b in available:
                            break
                    else:
                        # Upstream can end a segment inside a pad away from its centre.
                        # Query the native copper group at its actual endpoint; no pad-box guess.
                        found = None
                        for k, candidate in enumerate(pending):
                            for x, y in candidate[:2]:
                                pts = driver.connected_points(x/1e6, y/1e6, layer)
                                if any((nm(px), nm(py)) in available and pl == layer for px, py, pl in pts):
                                    found = (k, (x, y))
                                    break
                            if found:
                                break
                        if not found:
                            raise ValueError("unanchored proposal component")
                        j, point = found
                        available.add(point)
                        a, b, width, _ = pending[j]
                    if b in available and a not in available:
                        a, b = b, a
                    if not driver.start_route(a[0]/1e6, a[1]/1e6, layer)["ok"]:
                        raise ValueError("PNS rejected route start")
                    # PNS imports net-class dimensions at start_route.
                    driver.set_track_width(width/1e6)
                    if not driver.route_to(b[0]/1e6, b[1]/1e6, MODE_WALKAROUND)["ok"]:
                        raise ValueError("PNS rejected proposed segment")
                    available.add(b)
                    del pending[j]
            finally:
                driver.cancel_route()
                driver.deselect_net(code)
            driver.save(str(board))
            check_saved_delta(before, records(board), name, code, proposed)
            driver.refresh_connectivity()
            groups = driver.pad_groups()
            if groups.get(code) != 1 or any(n not in groups or groups[n] > k for n, k in before_groups.items()):
                raise ValueError("PNS connectivity did not confirm the proposal")
        budget()
        if _markers(driver) - old_drc:
            raise ValueError("new DRC markers")
        budget()
