"""Generate single-ended Agent calibration rows from a converted KiCad workboard."""
import argparse
import json
import math
from pathlib import Path

from route_agent.integrations.lceda.constraints import calibration_source


def calibrate(geometry, layer, widths, mask_mm, mask_dk):
    from .lceda_native_sim import fields

    stack = geometry["stackup"]
    if layer not in (1, 2) or len(stack) < 3:
        raise ValueError("outer microstrip requires an explicit stack")
    metal, gap, ref = (stack if layer == 1 else stack[::-1])[:3]
    if (metal["id"] != layer or [x["type"] for x in (metal, gap, ref)] != ["copper", "dielectric", "copper"]
            or not widths or not math.isfinite(mask_mm) or mask_mm < 0 or not math.isfinite(mask_dk)
            or mask_dk < 1 or (mask_mm == 0 and mask_dk != 1)):
        raise ValueError("invalid microstrip or mask")
    dk = gap.get("permittivity")
    if type(dk) not in (float, int) or not math.isfinite(dk) or dk < 1:
        raise ValueError("missing or invalid dielectric constant")
    profile = dict(height_mm=gap["thickness_mm"], thickness_mm=metal["thickness_mm"],
                   dk=dk, mask_mm=mask_mm, mask_dk=mask_dk)
    results, rows = [], []
    for width in widths:
        if (not math.isfinite(width) or width <= 0 or round(width, 6) != width
                or round(width * 1e6) > 2147483647 or widths.count(width) > 1):
            raise ValueError("expected unique widths on the nm grid")
        resolved = fields(profile, width)
        if not resolved["passed"]:
            raise ValueError(f"section did not converge at {width} mm")
        results.append(resolved)
        row = dict(layer=layer, referenceLayer=ref["id"], widthMm=width,
                   impedanceOhm=resolved["fem"][-1]["Z_ohm"])
        row["source"] = calibration_source(stack, row, mask_mm, mask_dk)
        rows.append(row)
    return dict(profile=profile, sections=results, impedanceCalibration=rows)


def main():
    import orp_layers
    import pcbnew
    from pcb_world.lceda.serialized import validate_serialized
    from pcb_world.lceda.stack import verify_dielectrics, verify_tracks, verify_via_spans

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--layer", type=int, choices=(1, 2), required=True)
    parser.add_argument("--width-mm", type=float, nargs="+", required=True)
    mask = parser.add_mutually_exclusive_group(required=True)
    mask.add_argument("--bare", action="store_true")
    mask.add_argument("--mask", type=float, nargs=2, metavar=("THICKNESS_MM", "DK"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    board = args.baseline / "board.kicad_pcb"
    geometry = json.loads((args.baseline / "board.geometry.json").read_bytes())
    validate_serialized(board, geometry)
    native = pcbnew.LoadBoard(str(board))
    copper, gaps = orp_layers.copper_section(native, pcbnew, board.read_text(encoding="utf8"))
    verify_dielectrics(geometry, copper, gaps)
    verify_via_spans(geometry, orp_layers.via_spans(native, pcbnew))
    tracks = orp_layers.source_tracks(native, pcbnew)
    lengths = verify_tracks(geometry, tracks, board=board)
    result = calibrate(geometry, args.layer, args.width_mm, *(args.mask or (0., 1.)))
    with args.out.open("x") as stream:
        json.dump(dict(result, copper=copper, gaps=gaps, sourceTracks=tracks, trackRecordLengthMm=lengths),
                  stream, allow_nan=False, indent=2)


if __name__ == "__main__":
    main()
