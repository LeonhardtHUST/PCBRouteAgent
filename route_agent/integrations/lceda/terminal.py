"""Length compensation at an inner-layer pair's final via, in editor mil."""

import math
from itertools import pairwise, product

from shapely import LineString, Point, Polygon

from .reference import _GRID, _ticks
from .repair import MIL
from .transition import _EPS, _check_retained, _lengths, _point, _positive, _segments, editor_lines


def _projection(legs, layer, pitch, tolerance, join_error=0.):
    """Measure co-directed overlaps and cumulative skew at corresponding sections."""
    def segments(leg):
        cursor = 0.
        for row in leg:
            a, b = map(lambda p: complex(*p), row["xyMil"])
            if row["layer"] == layer:
                yield cursor, a, b
            cursor += abs(b-a)

    spans = []
    for p, a, b in segments(legs[0]):
        rotate = (b-a).conjugate()/abs(b-a)
        for n, u, v in segments(legs[1]):
            start, end = (u-a)*rotate, (v-a)*rotate
            if end.real <= start.real or abs((end-start).imag) > _EPS:
                continue
            lo, hi = max(0., start.real), min(abs(b-a), end.real)
            if hi-lo > _EPS:
                spans.append((p+lo, n+lo-start.real, hi-lo, abs(start.imag)))
    a_end = b_end = coupled = skew = 0.
    for x, y, length, distance in sorted(spans):
        # An imported endpoint can project just past the rounded new LINE.
        # Count that sliver once, bounded by the measured joint displacement.
        overlap = max(0., a_end-x, b_end-y)
        if overlap > join_error+_EPS:
            raise ValueError("ambiguous parallel overlaps")
        a_end, b_end = max(a_end, x+length), max(b_end, y+length)
        if abs(distance-pitch) <= tolerance+_EPS:
            coupled += max(0., length-overlap)
        skew = max(skew, abs(x-y))
    if not coupled:
        raise ValueError("missing matched parallel span")
    return coupled*MIL, skew*MIL


def _planes(references, layer, via, radius, margin):
    """Only the measured circular antipad may interrupt the last via entry."""
    if not isinstance(references, dict) or len(references) != 2 or layer in references:
        raise ValueError("expected two adjacent references")
    centre = Point(via)
    for key, plane in references.items():
        if (type(key) is not int or key <= 0 or not isinstance(plane, Polygon)
                or plane.is_empty or not plane.is_valid):
            raise ValueError("invalid reference island")
        hole = next((Polygon(ring) for ring in plane.interiors if Polygon(ring).contains(centre)), None)
        if hole is None:
            raise ValueError("missing via antipad")
        inner = plane.distance(centre)
        outer = max(math.dist(via, p) for p in hole.exterior.coords)
        if inner <= radius or outer-inner > margin+_EPS:
            raise ValueError("unverified via antipad")
        yield plane, plane.union(hole)


class _Terminal:
    def __init__(self, legs, *, nets, line, end_line, via_xy, via_diameter, spacing, min_arm_gap,
                 min_segment, max_reserve, max_offset, max_overshoot, max_skew_mm,
                 pitch, pitch_tolerance, obstacles, references, margin):
        if (len(legs) != 2 or not legs[0] or len(legs[1]) < 2 or isinstance(nets, str)
                or len(nets) != 2 or not all(isinstance(n, str) and n for n in nets) or nets[0] == nets[1]
                or not all(map(_positive, (via_diameter, spacing, min_arm_gap, min_segment, max_reserve,
                                          max_offset, max_overshoot, pitch, margin)))
                or any(type(v) not in (float, int) or not 0 <= v < math.inf for v in (pitch_tolerance, max_skew_mm))
                or pitch_tolerance >= pitch):
            raise ValueError("invalid terminal constraints")
        self.legs, self.net, self.ids = legs, nets[1], [line, end_line]
        self.row, last = legs[1][-2:]
        self.layer, self.width = self.row["layer"], self.row["widthMil"]
        seen = set()
        for leg, name in zip(legs, nets, strict=True):
            if (self.layer not in range(15, 47) or leg[0]["layer"] != 2 or leg[-1]["layer"] != self.layer
                    or any(r["layer"] not in (2, self.layer) for r in leg)
                    or any(a["layer"] > b["layer"] for a, b in pairwise(leg))):
                raise ValueError("expected bottom and inner tracks in path order")
            previous = None
            for row in leg:
                a, b = map(_point, row["xyMil"])
                if (not isinstance(row["id"], str) or not row["id"] or row["id"] in seen
                        or row.get("net", name) != name or type(row["layer"]) is not int or row["layer"] <= 0
                        or not _positive(row["widthMil"]) or a == b or row.get("coincidentWith")
                        or (previous is not None and previous != a)):
                    raise ValueError("invalid or disconnected source path")
                previous = b
                seen.add(row["id"])
            for layer in (2, self.layer):
                parts = [r["xyMil"] for r in leg if r["layer"] == layer]
                path = LineString([parts[0][0], *(q for _, q in parts)])
                if path.is_closed or not path.is_simple:
                    raise ValueError("intersecting terminal path")
        if ([self.row["id"], last["id"]] != self.ids or last["layer"] != self.layer
                or last["widthMil"] != self.width or pitch <= self.width
                or any(r.get("locked") is not False or r.get("enclosed") for r in (self.row, last))):
            raise ValueError("wrong, hidden or locked terminal tracks")
        self.start, self.joint = map(tuple, self.row["xyMil"])
        self.via = _point(via_xy)
        if any(LineString(row["xyMil"]).distance(Point(self.via)) <= (via_diameter+row["widthMil"])/2+_EPS
               for row in legs[1][:-2]):
            raise ValueError("retained trace touches terminal via")
        self.axis = k = int(self.start[0] == self.joint[0])
        self.forward = 1 if self.joint[k] > self.start[k] else -1
        self.side = 1 if self.via[1-k] > self.joint[1-k] else -1
        self.d = (self.via[k]-self.joint[k])*self.forward
        self.before = _lengths(legs)
        self.delta = self.before[0]-self.before[1]
        if (tuple(last["xyMil"][1]) != self.via or self.start[1-k] != self.joint[1-k] or self.d <= 0
                or abs(self.d-abs(self.via[1-k]-self.joint[1-k])) > _EPS or self.delta <= 0):
            raise ValueError("expected shorter axial and 45-degree via entry")
        self.via_radius, self.spacing = via_diameter/2, spacing
        self.min_arm_gap, self.min_segment = min_arm_gap, min_segment
        self.limits = max_reserve, max_offset, max_overshoot
        self.max_skew, self.margin = max_skew_mm, margin
        self.projection = self.layer, pitch, pitch_tolerance
        self.coupled, self.local = _projection(legs, *self.projection)
        self.planes = list(_planes(references, self.layer, self.via, self.via_radius, margin))
        self._reference([self.start, self.joint, self.via], self.width/2)
        self.obstacles = list(obstacles)
        if not self.obstacles or any(shape.is_empty or not shape.is_valid or type(gap) not in (float, int)
                                     or not 0 <= gap < math.inf for shape, gap in self.obstacles):
            raise ValueError("missing or invalid terminal obstacles")

    def _reference(self, points, radius):
        lead, path = LineString(points[:-1]), LineString(points)
        margins = []
        for island, supported in self.planes:
            if not island.covers(lead) or not supported.covers(path):
                raise ValueError("missing reference outside via antipad")
            margins.extend((lead.distance(island.boundary), path.distance(supported.boundary)))
        available = min(margins)-radius-self.margin
        if available < 0:
            raise ValueError("missing full-width terminal reference")
        return available

    def _local(self, point):
        k = self.axis
        return ((point[k]-self.joint[k])*self.forward, (point[1-k]-self.joint[1-k])*self.side)

    def generate(self, reserve, chamfer, overshoot):
        # Three 45-degree cutbacks shorten the two vertical arms and the crossbar.
        c, tip = chamfer, self.d+overshoot
        h = round((self.delta + 3*c*(2-math.sqrt(2)) + math.sqrt(2)*(self.d-overshoot))*_GRID/2)/_GRID
        if (not 0 < reserve <= self.limits[0] or not 0 < h <= self.limits[1]
                or not 0 < overshoot <= self.limits[2] or c <= 0 or h-c <= max(tip, c)
                or reserve+tip <= 3*c or reserve >= math.dist(self.start, self.joint)):
            raise ValueError("reversed or out-of-bounds terminal fold")
        points = [self.start]
        for x, y in [(-reserve, 0), (c-reserve, c), (c-reserve, h-c), (2*c-reserve, h),
                     (tip-c, h), (tip, h-c), (tip, tip)]:
            k = self.axis
            xy = self.joint[k]+self.forward*x, self.joint[1-k]+self.side*y
            points.append(xy[::-1] if k else xy)
        return _segments([*points, self.via], self.row, self.net)

    def measure(self, lines, editor_grid=False):
        if len(lines) != 8 or type(editor_grid) is not bool:
            raise ValueError("expected eight terminal lines")

        def anchor(p):
            return tuple(round(x, 4) for x in p) if editor_grid else p

        width = round(self.width, 4) if editor_grid else self.width
        points = [anchor(self.start)]
        for row in lines:
            if set(row) != {"net", "layer", "width", "x1", "y1", "x2", "y2"}:
                raise ValueError("invalid terminal line schema")
            a, b = _point((row["x1"], row["y1"])), _point((row["x2"], row["y2"]))
            if (row["net"] != self.net or type(row["layer"]) is not int or row["layer"] != self.layer
                    or not _positive(row["width"]) or row["width"] != width or a != points[-1] or b != anchor(b)
                    or math.dist(a, b) < self.min_segment-_EPS):
                raise ValueError("broken, mismatched or short terminal line")
            points.append(b)
        if points[-1] != anchor(self.via):
            raise ValueError("changed terminal endpoint")

        # Recover the three independent dimensions in the original axial frame.
        # Compare every bend, including the opposite diagonal into the fixed via.
        local = [self._local(p) for p in points]
        reserve = self._local(anchor(self.joint))[0]-local[1][0]
        chamfer = local[2][0]-local[1][0]
        overshoot = local[7][0]-local[8][0]
        reserve, chamfer, overshoot = (_ticks(x)/_GRID for x in (reserve, chamfer, overshoot))
        expected = self.generate(reserve, chamfer, overshoot)
        if any(math.dist(p, anchor((r["x2"], r["y2"]))) > _EPS for p, r in zip(points[1:], expected, strict=True)):
            raise ValueError("invalid terminal fold geometry")

        path, radius = LineString(points), width/2
        parts = [LineString((a, b)) for a, b in pairwise(points)]
        arm_gap = parts[2].distance(parts[6])-width
        overlap = max(0., min(local[3][1], local[6][1])-max(local[2][1], local[7][1]))
        if (arm_gap < self.min_arm_gap-_EPS or not path.is_simple
                or any(a.distance(b) <= width for i, a in enumerate(parts) for b in parts[i+3:])):
            raise ValueError("terminal arm clearance or shortcut")
        via_gap = LineString(points[:-1]).distance(Point(self.via))-self.via_radius-radius
        if via_gap < self.spacing-_EPS:
            raise ValueError("premature terminal via contact")
        retained = self.legs[1][:-2]
        _check_retained(retained, dict(self.row, widthMil=width), points)
        available = min(path.distance(shape)-gap-radius for shape, gap in self.obstacles)
        if available < -_EPS:
            raise ValueError("terminal obstacle clearance violation")
        reference = self._reference(points, radius)
        changed = [dict(layer=self.layer, xyMil=[a, b], widthMil=width) for a, b in pairwise(points)]
        final = [self.legs[0], [*retained, *changed]]
        pair_gap = min(LineString(p["xyMil"]).distance(LineString(q["xyMil"]))-(p["widthMil"]+q["widthMil"])/2
                       for p in final[0] for q in final[1] if p["layer"] == q["layer"])
        if pair_gap < self.spacing-_EPS:
            raise ValueError("terminal pair clearance violation")
        after = _lengths(final)
        skew = abs(after[0]-after[1])*MIL
        join_error = math.dist(points[0], self.start)
        coupled, local_skew = _projection(final, *self.projection, join_error)
        if skew > self.max_skew or local_skew > self.local+join_error*MIL+_EPS:
            raise ValueError("terminal length or local skew over budget")
        return dict(removeLines=self.ids.copy(), beforeMm=[x*MIL for x in self.before], afterMm=[x*MIL for x in after],
                    skewBeforeMm=self.delta*MIL, skewAfterMm=skew, reserveMil=reserve, chamferMil=chamfer,
                    overshootMil=overshoot, offsetMil=local[4][1]-local[1][1], minPairGapMil=pair_gap,
                    minArmGapMil=arm_gap, opposedOverlapMil=overlap, viaGapMil=via_gap, obstacleMarginMil=available,
                    referenceMarginMil=reference, coupledBeforeMm=self.coupled, coupledAfterMm=coupled, maxLocalSkewMm=local_skew)


def measure_terminal(legs, lines, *, editor_grid=False, **limits):
    """Remeasure an ordered terminal fold. Only reopened LINEs use four-place mil precision."""
    return _Terminal(legs, **limits).measure(lines, editor_grid)


def terminal_candidates(legs, *, reserves, chamfers, overshoots, **limits):
    """Replace the short leg's last axial and diagonal tracks with eight segments.

    Supply two verified bottom-to-inner paths, long leg first, and the adjacent
    filled reference islands keyed by layer. Obstacles are (shape, keepout)
    pairs excluding the two paths and final via. Include obstacle radii and
    spacing in keepout. Lengths exclude via barrels. Dimensions are in mil
    except max_skew_mm. Local skew compares co-directed inner-layer spans.
    """
    pair = _Terminal(legs, **limits)
    choices = reserves, chamfers, overshoots
    if any(not values or any(_ticks(v) <= 0 for v in values) for values in choices):
        raise ValueError("invalid terminal search ranges")
    result, rejected = [], set()
    for choice in product(*choices):
        try:
            lines = pair.generate(*choice)
            metrics = pair.measure(lines)
            pair.measure(editor_lines(lines), editor_grid=True)
            result.append(dict(lines=lines, **metrics))
        except ValueError as exc:
            rejected.add(str(exc))
    if not result:
        raise ValueError("no safe terminal fold: " + ", ".join(sorted(rejected)))
    return result
