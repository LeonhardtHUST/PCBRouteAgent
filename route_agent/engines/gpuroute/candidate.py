"""Bounded proposal contract: straight segments on one named layer, coordinates in integer nm."""
from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

_LIMIT = 64 * 1024 * 1024


def read_file(path):
    with Path(path).open("rb") as stream:
        data = stream.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        raise ValueError("snapshot exceeds adapter limit (64 MiB)")
    return data.decode("utf-8")


def nm(value):
    if type(value) not in (float, int, str, Decimal):
        raise ValueError("invalid millimetre value")
    n = Decimal(str(value))
    if not n.is_finite() or n.copy_abs() > 100000:
        raise ValueError("invalid coordinate or dimension")
    if not n:
        return 0
    # Decimal arithmetic can round excess digits onto the grid before validation.
    sign, digits, exponent = n.as_tuple()
    scale = exponent + 6
    if scale < 0:
        cut = -scale
        if cut >= len(digits) or any(digits[-cut:]):
            raise ValueError("coordinate is not on the nm grid")
        digits, scale = digits[:-cut], 0
    magnitude = 0
    for digit in digits:
        magnitude = magnitude * 10 + digit
    return (-magnitude if sign else magnitude) * 10**scale


def literal(name):
    # Escaping for fnmatchcase, NOT the shell. --option=value also handles '-' in net names.
    return "".join({"[": "[[]", "*": "[*]", "?": "[?]"}.get(c, c) for c in name)


def segment(a, b, width, layer):
    if len(a) != 2 or len(b) != 2:
        raise ValueError("two-axis coordinates required")
    a, b = sorted((tuple(map(nm, a)), tuple(map(nm, b))))
    w = nm(width)
    if a == b or w <= 0:
        raise ValueError("degenerate segment")
    return (a, b, w, layer)


def proposals(solution, name, layer, fence):
    allowed = {"format", "version", "tracks", "vias", "unrouted", "conflicts", "stats", "history", "digest"}
    if (not isinstance(solution, dict) or set(solution) - allowed or solution.get("format") != "gpuroute-solution"
        or type(solution.get("version")) is not int or solution["version"] != 1 or solution.get("vias") != []
        or solution.get("unrouted") != [] or solution.get("conflicts") != {}):
        raise ValueError("incomplete or unsupported gpuroute solution")
    tracks = solution.get("tracks")
    if not isinstance(tracks, list) or not 0 < len(tracks) <= 10000:
        raise ValueError("empty or oversized net proposal")
    if fence is not None:
        x1, y1, x2, y2 = map(nm, fence)
        if x1 >= x2 or y1 >= y2:
            raise ValueError("degenerate fence")
    out = []
    for t in tracks:
        if not isinstance(t, dict) or set(t) != {"a", "b", "width", "layer", "net_name"} or (t["net_name"], t["layer"]) != (name, layer):
            raise ValueError("foreign net/layer or unsupported geometry")
        s = segment(t["a"], t["b"], t["width"], layer)
        if fence is not None:
            for x, y in s[:2]:
                if not (2*x1 + s[2] <= 2*x <= 2*x2 - s[2] and 2*y1 + s[2] <= 2*y <= 2*y2 - s[2]):
                    raise ValueError("copper envelope crosses net fence")
        out.append(s)
    if len(out) != len(set(out)):
        raise ValueError("duplicate proposal segment")
    return out


def solve(board, name, layer, layers, backend, deadline):
    """Never invoke the upstream board importer, replace-unlocked or region-selection mode."""
    cwd = Path(board).parent
    def run(module, *args):
        left = deadline - time.monotonic()
        if not math.isfinite(left) or left <= 0:
            raise TimeoutError("gpuroute request deadline exceeded")
        subprocess.run([sys.executable, "-m", module, *args], check=True, cwd=cwd, timeout=left,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run("gpuroute.kicad.export", str(board), "problem.json", "--backend", "sexpr")
    problem = json.loads(read_file(cwd / "problem.json"))
    if (problem.get("format"), problem.get("version"), problem.get("units")) != ("gpuroute-problem", 1, "mm"):
        raise ValueError("unsupported problem schema or units")
    names = [n["name"] for n in problem["nets"]]
    if names.count(name) != 1 or [entry["name"] for entry in problem["layers"]] != layers:
        raise ValueError("exported net or copper layer map disagrees with PNS")
    disabled = ["--disable-layer=" + other for other in layers if other != layer]
    run("gpuroute.route", "problem.json", "solution.json", "--backend", backend, "--only-net=" + literal(name),
        "--no-vias", "--fail-on-baseline-shorts", *disabled)
    return json.loads(read_file(cwd / "solution.json"), parse_float=Decimal)


# Compare all serialized top-level KiCad forms, not only the lossy standard driver views.
_TOKEN = re.compile(r'\s+|;[^\n]*|"(?:\\.|[^"\\])*"|[()]|[^\s()";]+')


def records(path):
    text = read_file(path)
    depth, pos, start = 0, 0, 0
    forms = Counter()
    root = False
    done = False
    for m in _TOKEN.finditer(text):
        if m.start() != pos:
            raise ValueError("invalid KiCad token")
        pos = m.end()
        token = m.group()
        if token.isspace() or token.startswith(";"):
            continue
        if done:
            raise ValueError("trailing board data")
        if token == "(":
            if depth == 1:
                if not root:
                    raise ValueError("invalid board root")
                start = m.start()
            depth += 1
        elif token == ")":
            if depth == 2:
                forms[text[start:m.end()]] += 1
            depth -= 1
            if depth == 0:
                done = True
            if depth < 0:
                raise ValueError("unbalanced board")
        elif depth < 2:
            if depth != 1 or token != "kicad_pcb" or root:
                raise ValueError("invalid board root")
            root = True
    if depth or pos != len(text) or not root or not done or not forms:
        raise ValueError("invalid KiCad snapshot")
    return forms


def check_saved_delta(before, after, name, code, expected):
    if before - after:
        raise ValueError("pre-existing board content was removed or modified")
    numeric_nets = {}
    def spelling(v):
        return json.loads(v) if v.startswith('"') else v
    for item, count in before.items():
        if not re.match(r"^\(\s*net(?=\s)", item):
            continue
        tokens = [m.group() for m in _TOKEN.finditer(item) if not m.group().isspace() and not m.group().startswith(";")]
        if len(tokens) != 5 or tokens[:2] != ["(", "net"] or tokens[-1] != ")":
            raise ValueError("unsupported net table declaration")
        net_id, label = tokens[2], spelling(tokens[3])
        if count != 1 or not net_id.isdecimal() or net_id in numeric_nets or label in numeric_nets.values():
            raise ValueError("ambiguous net table")
        numeric_nets[net_id] = label
    actual = Counter()
    for item, count in (after - before).items():
        words = [m.group() for m in _TOKEN.finditer(item) if not m.group().isspace() and not m.group().startswith(";")]
        if words[:2] != ["(", "segment"] or words[-1:] != [")"]:
            raise ValueError("unexpected non-segment board change")
        idx, fields = 2, {}
        while idx < len(words)-1:
            if words[idx] != "(":
                raise ValueError("malformed segment")
            end = words.index(")", idx+2)
            k, v = words[idx+1], words[idx+2:end]
            if k in fields or k not in {"start", "end", "width", "layer", "net", "uuid", "tstamp"} or "(" in v:
                raise ValueError("unexpected segment attribute")
            fields[k] = v
            idx = end+1
        for k in ("width", "layer", "net"):
            if len(fields.get(k, ())) != 1:
                raise ValueError("missing or ambiguous field")
        n = fields["net"][0]
        if not ((n == str(code) and numeric_nets.get(n) == name) or (n.startswith('"') and spelling(n) == name)):
            raise ValueError("net in stored segment differs")
        s = segment(fields["start"], fields["end"], fields["width"][0], spelling(fields["layer"][0]))
        actual[s] += count
    if actual != Counter(expected):
        raise ValueError("PNS did not persist exactly the proposed copper")
