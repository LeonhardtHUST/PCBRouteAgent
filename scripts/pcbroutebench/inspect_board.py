"""Reopen a candidate board in a fresh native kicad_rl_router engine and dump geometry/connectivity.

Replaces the v1 SWIG `pcbnew` inspect_board.py on hosts where the `_pcbnew` Python
module is not installed. Uses PCBWorld's KiCadDriver (native C++ KiCad board reload
and native connectivity). Coordinates are integer nm like v1.
"""
import json
import os
import sys
from pathlib import Path

from route_agent.engines.kicad.driver import KiCadDriver, LazyEngine

U = 1000000


def point(x_mm, y_mm):
    return [round(x_mm * U), round(y_mm * U)]


def main():
    d = Path(sys.argv[1])
    f = json.loads((d / "case.json").read_text())
    ls = f["layers"]
    drv = KiCadDriver(LazyEngine(str((d / "board.kicad_pcb").resolve()), str((d / "board.kicad_pro").resolve())))
    try:
        nets = drv.nets()  # net_code -> name
        drv.refresh_connectivity()
        t = [
            [nets[x.net_code], point(x.x1_mm, x.y1_mm), point(x.x2_mm, x.y2_mm), round(x.width_mm * U), drv.lm.name_from_board(x.layer)]
            for x in drv.e.get_tracks()
        ]
        v = []
        for item in drv.e.get_vias():
            layers = list(item.layers)
            top, bot = ls.index(layers[0]), ls.index(layers[-1])
            v.append([
                nets[item.net_code],
                point(item.x_mm, item.y_mm),
                top,
                bot,
                round(item.diameter_mm * U),
                round(item.drill_mm * U),
            ])
        pads = {}
        pad_count_by_net = {}
        for p in drv.pads():
            n = nets[p.net_code]
            pads.setdefault(n, []).append(point(p.x_mm, p.y_mm))
            pad_count_by_net[n] = pad_count_by_net.get(n, 0) + 1
        groups = drv.pad_groups()
        rats = drv.ratsnest()
        joined = []
        for name in f["targets"]:
            code = next(c for c, nm in nets.items() if nm == name)
            if pad_count_by_net.get(name, 0) >= 2 and groups.get(code, 0) == 1 and not any(r.net_code == code for r in rats):
                joined.append(name)
        (d / "reopened.json").write_text(json.dumps(dict(
            tracks=t, vias=v, joined=sorted(set(joined)), pads=pads,
            pad_groups=groups, engine="kicad_rl_router",
            native_build_dir=os.environ.get("PCBWORLD_KICAD_RL_BUILD_DIR", ""),
        ), ensure_ascii=False, indent=2) + "\n")
    finally:
        drv.close()


if __name__ == "__main__":
    import os
    main()
