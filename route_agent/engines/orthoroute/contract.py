"""Strict proposal subset of ORP/ORS 1.0; not electrical/manufacturing acceptance."""
import gzip
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from route_agent.engines.orthoroute import PIN

_LIMIT = 128 * 1024 * 1024
_EXTRA = {"source_tracks", "source_vias", "tracks", "vias", "zones", "keepouts", "holes", "source_zones", "source_keepouts"}
_ORP = {"format_version", "metadata", "board", "pads", "nets", "layers", "drc_rules", "grid_parameters"}


def nm(x):
    if type(x) not in (int, float, Decimal):
        raise ValueError("expected a number in millimetres")
    d = Decimal(str(x))
    # Convert from the coefficient and exponent, not Decimal arithmetic under
    # the caller's finite precision. Reject before exponentiation for tiny values.
    if not d.is_finite() or d.copy_abs() > 100000:
        raise ValueError("coordinate/dimension out of bounds")
    if not d:
        return 0
    sign, digits, exp = d.as_tuple()
    scale = exp + 6
    if scale < 0:
        cut = -scale
        if cut >= len(digits) or any(digits[-cut:]):
            raise ValueError("coordinate not on nm grid")
        digits, scale = digits[:-cut], 0
    n = 0
    for digit in digits:
        n = n*10 + digit
    return (-n if sign else n) * 10**scale


def read(path):
    with open(path, "rb") as stream:
        opener = gzip.open if stream.read(2) == b"\x1f\x8b" else open
    with opener(path, "rb") as stream:
        data = stream.read(_LIMIT+1)
    if len(data) > _LIMIT:
        raise ValueError("exchange exceeds 128 MiB decoded limit")
    def unique(items):
        out = {}
        for k, v in items:
            if k in out:
                raise ValueError(f"duplicate JSON key {k!r}")
            out[k] = v
        return out
    return json.loads(data, parse_float=Decimal, object_pairs_hook=unique)


def pt(p):
    if not isinstance(p, dict) or set(p) != {"x", "y"}:
        raise ValueError("missing point")
    return nm(p["x"]), nm(p["y"])


def positive(v):
    n = nm(v)
    if n <= 0:
        raise ValueError("positive dimension required")
    return n


def envelope(p, size, box):
    return all(2*box[i]+size <= 2*p[i] <= 2*box[i+2]-size for i in (0, 1))


def validate_input(data):
    if not isinstance(data, dict) or data.get("format_version") != "1.0" or not _ORP <= set(data) <= _ORP | _EXTRA:
        raise ValueError("unsupported ORP schema")
    if any(data.get(k) not in (None, [], {}) for k in _EXTRA):
        raise ValueError("headless cannot preserve existing copper, cuts or obstacles")
    projection = data["metadata"].get("copper_projection")
    if projection is not None:
        if (set(projection) != {"source_tracks","source_vias","board_zone_count","footprint_zone_count"}
            or projection["source_tracks"] != [] or projection["source_vias"] != []
            or any(type(projection[k]) is not int or projection[k] != 0 for k in ("board_zone_count","footprint_zone_count"))):
            raise ValueError("native source projection contains copper or unknown obstacles")
    if set(data["board"]) - {"bounds", "layer_count", "thickness"}:
        raise ValueError("unsupported board geometry/obstacles")
    b = data["board"]["bounds"]
    box = tuple(nm(b[k]) for k in ("x_min", "y_min", "x_max", "y_max"))
    if box[2] <= box[0] or box[3] <= box[1]:
        raise ValueError("invalid board bounds")
    grid = data["grid_parameters"]
    # These literal spellings belong to distinct exporters, not a common
    # prefix. The origin-relative form is only admitted when there is no
    # coordinate translation and the exporter's redundant bounds agree.
    keys = ("x_min", "y_min", "x_max", "y_max")
    if set(b) - {*keys, "width", "height"} or any(
        axis in b and nm(b[axis]) != box[i+2]-box[i]
        for i, axis in enumerate(("width", "height"))
    ):
        raise ValueError("unknown or contradictory board bounds")
    if set(grid) - {"grid_pitch", "coordinate_system", "board_bounds_used", "expansion_margin"}:
        raise ValueError("unsupported grid metadata")
    frame = grid.get("coordinate_system")
    native = "PCB coordinates in millimeters"
    relative = native + ", origin at board bounds minimum"
    if frame not in (native, relative) or nm(grid.get("grid_pitch")) != 400000:
        raise ValueError("unknown reference frame or unsupported grid pitch")
    if frame == relative and (box[:2] != (0,0) or "board_bounds_used" not in grid):
        raise ValueError("relative frame origin or bounds not independently established")
    if "board_bounds_used" in grid:
        g = grid["board_bounds_used"]
        if not isinstance(g,dict) or set(g) != set(keys) or tuple(nm(g[k]) for k in keys) != box:
            raise ValueError("grid reference bounds disagree with board")
    layers = [x["name"] for x in data["layers"]]
    n = data["board"]["layer_count"]
    if type(n) is not int or len(layers) != n or not 2 <= n <= 32 or len(set(layers)) != n or layers[0] != "F.Cu" or layers[-1] != "B.Cu":
        raise ValueError("invalid physical stack")
    if any(type(x.get("stackup_position")) is not int or x["stackup_position"] != i or x.get("is_routing_layer") is not True
           or x.get("type") != "signal" for i, x in enumerate(data["layers"])):
        raise ValueError("dedicated plane or ambiguous/non-routable physical layer")
    rules = data["drc_rules"]
    if rules.get("netclasses") != {} or set(rules)-{"default", "netclasses", "min_values"}:
        raise ValueError("nonuniform or ambiguous routing rules")
    d = rules["default"]
    fields = {"track_width", "clearance", "via_diameter", "via_drill"}
    if set(d) - fields - {"netclass"} or d.get("netclass","Default") != "Default":
        raise ValueError("ambiguous default profile")
    dims = {k: positive(d[k]) for k in ("track_width", "clearance", "via_diameter", "via_drill")}
    minima = rules.get("min_values", {})
    if set(minima) != fields or any(k not in minima or positive(minima[k]) > v for k,v in dims.items()) or dims["via_drill"] >= dims["via_diameter"]:
        raise ValueError("invalid or missing dimension minimum")
    names = {}
    for net in data["nets"]:
        name = net["name"]
        if not isinstance(name, str) or not name or name in names or net["id"] != name or net.get("netclass") != "Default":
            raise ValueError("ambiguous net names or nonuniform profile")
        names[name] = net
    pads, pads_by_net = {}, defaultdict(set)
    for pad in data["pads"]:
        ident, name = pad["id"], pad["net_name"]
        if not isinstance(ident, str) or not ident or ident in pads or name not in names or pad.get("net_id") != name:
            raise ValueError("unassigned/ambiguous pads")
        if pad["shape"] != "circle" or nm(pad.get("angle")) != 0:
            raise ValueError("unsupported pad outline/rotation")
        ctr = pt(pad["position"])
        sx, sy = positive(pad["size"]["width"]), positive(pad["size"]["height"])
        if sx != sy:
            raise ValueError("noncircular pad")
        drill = None if pad["drill_size"] is None else positive(pad["drill_size"])
        if drill is not None:
            if drill >= sx or pad["layer"] not in ("THRU", "F.Cu", "B.Cu"):
                raise ValueError("ambiguous pad drill/span")
        elif pad["layer"] not in ("F.Cu", "B.Cu"):
            raise ValueError("unsupported SMD pad layer")
        if not envelope(ctr, sx, box):
            raise ValueError("pad outside rectangular envelope")
        pads[ident] = (name, ctr, sx, drill, pad["layer"])
        pads_by_net[name].add(ident)
    for name, net in names.items():
        actual = pads_by_net[name]
        terms = net["terminals"]
        if set(t["pad_id"] for t in terms) != actual or len(terms) != len(actual) or type(net["pad_count"]) is not int or net["pad_count"] != len(actual):
            raise ValueError("terminal/pad table disagrees")
        if any(pt(t["position"]) != pads[t["pad_id"]][1] or t["layer"] != pads[t["pad_id"]][4] for t in terms):
            raise ValueError("terminal geometry differs")
        if net.get("is_routable") is not (len(actual) >= 2):
            raise ValueError("routability metadata differs")
    wanted = sorted(name for name, net in names.items() if net["is_routable"])
    if not wanted:
        raise ValueError("no routable net")
    return {"layers": layers, "box": box, "dims": dims, "pads": pads, "wanted": wanted}


def validate_solution(ors, contract, spans=(), net_scopes=None):
    if set(ors) != {"format_version", "metadata", "geometry", "iteration_metrics", "statistics"} or ors["format_version"] != "1.0":
        raise ValueError("unsupported ORS schema")
    stats = ors["statistics"]
    if (ors["metadata"].get("converged") is not True or stats.get("converged") is not True or
        type(stats.get("final_overuse_count")) is not int or stats["final_overuse_count"] != 0 or nm(stats.get("final_overflow_cost")) != 0):
        raise ValueError("solver did not converge")
    geom = ors["geometry"]
    wanted = set(contract["wanted"])
    if set(geom) != {"by_net", "all_tracks", "all_vias", "layer_usage"} or set(geom["by_net"]) != wanted:
        raise ValueError("incomplete/unexpected solution nets or geometry")
    ls, dims = contract["layers"], contract["dims"]
    allowed_spans = {tuple(sorted((ls.index(a), ls.index(b)))) for a,b in spans}
    result = {}
    def normalize(t, via):
        keys = {"position", "from_layer", "to_layer", "diameter", "drill"} if via else {"layer", "start", "end", "width"}
        if set(t) != keys | {"net_id"}:
            raise ValueError("unsupported geometry object")
        net = t["net_id"]
        if net not in wanted:
            raise ValueError("unsolicited net")
        box, scope = (net_scopes or {}).get(net, (contract["box"], ls))
        frame = contract["box"]
        box = (max(frame[0],box[0]),max(frame[1],box[1]),min(frame[2],box[2]),min(frame[3],box[3]))
        if via:
            a,b = sorted((ls.index(t["from_layer"]), ls.index(t["to_layer"])))
            dia,hole = positive(t["diameter"]), positive(t["drill"])
            if a == b or (a,b) not in allowed_spans or not set(ls[a:b+1]) <= set(scope):
                raise ValueError("via span not explicitly authorised")
            if (dia,hole) != (dims["via_diameter"],dims["via_drill"]):
                raise ValueError("via dimensions disagree with ORP")
            p = pt(t["position"])
            if not envelope(p,dia,box):
                raise ValueError("via crosses fence")
            return net,p,a,b,dia,hole
        layer = t["layer"]
        if layer not in ls or layer not in scope:
            raise ValueError("unexpected track layer")
        a,b = sorted((pt(t["start"]),pt(t["end"])))
        w = positive(t["width"])
        if a == b or w != dims["track_width"] or not all(envelope(p,w,box) for p in (a,b)):
            raise ValueError("track degenerate, outside fence or dimensions disagree with ORP")
        return net,a,b,w,layer
    for key, flat, via in (("tracks", "all_tracks", False), ("vias", "all_vias", True)):
        by_net = []
        for net,n in geom["by_net"].items():
            if set(n) != {"net_id", "tracks", "vias"} or n["net_id"] != net:
                raise ValueError("net table disagrees")
            for item in n[key]:
                if "net_id" in item:
                    raise ValueError("embedded conflicting net ID")
                by_net.append(normalize(item | {"net_id":net},via))
        normalized = Counter(normalize(t,via) for t in geom[flat])
        count = stats.get("total_"+key)
        if normalized != Counter(by_net) or any(n != 1 for n in normalized.values()) or type(count) is not int or count != len(by_net):
            raise ValueError("flat/grouped/statistics geometry disagrees or duplicate")
        result[key] = sorted(by_net)
    if {n for n,*_ in result["tracks"]} != wanted:
        raise ValueError("missing track geometry for routable nets")
    usage=geom["layer_usage"]
    if any(type(v) is not int for v in usage.values()) or usage != dict(Counter(row[-1] for row in result["tracks"])):
        raise ValueError("layer usage conflicts with exact geometry")
    return {"tracks": result["tracks"], "vias": result["vias"], "evidence": "ORS proposal; connectivity, fabrication and DRC unverified"}


def run(root, orp, out, timeout_s, max_iterations, backend):
    root = Path(root).resolve(strict=True)
    if not math.isfinite(timeout_s) or timeout_s <= 0 or type(max_iterations) is not int or not 1 <= max_iterations <= 1000:
        raise ValueError("invalid routing resource request")
    deadline = time.monotonic()+timeout_s
    def remaining():
        left = deadline-time.monotonic()
        if left <= 0:
            raise TimeoutError("OrthoRoute deadline")
        return left
    cmd = ["git","-C",str(root)]
    sha = subprocess.check_output(cmd+["rev-parse","HEAD"],text=True,timeout=remaining()).strip()
    clean = subprocess.check_output(cmd+["status","--porcelain","--untracked-files=all"],text=True,timeout=remaining()).strip()
    if sha != PIN or clean:
        raise ValueError("unexpected OrthoRoute checkout or tracked/untracked changes")
    env = {k:v for k,v in os.environ.items() if not k.startswith(("ORTHO_", "KICAD_API_", "GPUROUTE_", "PYTHONPATH"))}
    env.update(PYTHONDONTWRITEBYTECODE="1",OPENBLAS_NUM_THREADS="1")
    if backend not in ("cpu","gpu"):
        raise ValueError("backend must be cpu or gpu")
    flag = "--cpu-only" if backend == "cpu" else "--use-gpu"
    subprocess.run([sys.executable,str(root/"main.py"),"headless",str(orp),"--output",str(out),"--max-iterations",str(max_iterations),flag],
                   cwd=out.parent,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                   timeout=remaining(),check=True)
    remaining()
    return read(out)


def digest(path):
    with open(path,"rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()
