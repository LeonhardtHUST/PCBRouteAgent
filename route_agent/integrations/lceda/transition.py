"""Joint fan-in and length tuning on two verified outer-layer transitions, in mil."""

import math
from itertools import pairwise, product

from shapely import LineString, MultiLineString, Point, line_merge

from .reference import _GRID, _ticks
from .repair import MIL

_EPS = 1e-8


def _positive(value):
    return type(value) in (float, int) and 0 < value < math.inf


def _point(xy):
    if len(xy) != 2 or not all(type(v) in (int, float) and math.isfinite(v) for v in xy):
        raise ValueError("invalid point")
    return tuple(xy)


def _via(leg):
    """Require one unbranched path on each side and one common via endpoint."""
    ends = []
    for layer in (1, 2):
        parts = [row["xyMil"] for row in leg if row["layer"] == layer]
        path = line_merge(MultiLineString(parts))
        if not isinstance(path, LineString) or not path.is_simple or path.is_closed:
            raise ValueError("disconnected, branched or intersecting transition")
        ends.append({path.coords[0], path.coords[-1]})
    via, = ends[0] & ends[1]
    return via


def _lengths(legs):
    return [math.fsum(LineString(row["xyMil"]).length for row in leg) for leg in legs]


def _segments(points, row, net):
    if tuple(row["xyMil"][0]) != points[0]:
        points = points[::-1]
    return [dict(net=net, layer=row["layer"], width=row["widthMil"], x1=x, y1=y, x2=u, y2=v)
            for (x, y), (u, v) in pairwise(points)]


def editor_lines(lines):
    """Project every new endpoint and width exactly once onto the editor grid."""
    return [dict(r, **{k: round(r[k], 4) for k in ("x1", "y1", "x2", "y2", "width")}) for r in lines]


def editor_translation(expected, actual):
    """The two fan-ins must move together, without distorting any chamfer."""
    shift = [actual[0][k]-expected[0][k] for k in ("x1", "y1")]
    if any(abs(r[k]-p[k]-shift[i % 2]) > _EPS for r, p in zip(actual, expected, strict=True)
           for i, k in enumerate(("x1", "y1", "x2", "y2"))):
        raise ValueError("nonuniform editor rounding")
    return shift


def _surroundings(obstacles, i, row, limit):
    axis = LineString(row["xyMil"])
    for shape, clearance, *tag in obstacles(i, row):
        if (shape.is_empty or not shape.is_valid or type(clearance) not in (float, int)
                or not 0 <= clearance < math.inf or tag not in ([], ["terminal"])):
            raise ValueError("invalid copper obstacle")
        terminal = None
        if tag:
            # A same-net terminal may touch only the initial or final segment.
            contacts = [j for j in (0, -1) if shape.distance(Point(axis.coords[j])) <= clearance + _EPS]
            if len(contacts) != 1:
                raise ValueError("ambiguous terminal contact")
            terminal, = contacts
        if axis.distance(shape) <= clearance + row["widthMil"]/2 + limit + 1/_GRID:
            yield shape, clearance + row["widthMil"]/2, terminal


def _check_retained(leg, row, points):
    """Line merging alone cannot detect a shortcut through the copper edges."""
    path = LineString(points)
    for fixed in leg:
        if fixed is row or fixed["layer"] != row["layer"]:
            continue
        limit = (row["widthMil"]+fixed["widthMil"])/2
        contact = set(map(tuple, row["xyMil"])).intersection(map(tuple, fixed["xyMil"]))
        checked = path
        if contact:
            # Exclude just the intended round joint, including polygon chord error.
            joint, = contact
            checked = path.difference(Point(joint).buffer((limit+_EPS)/math.cos(math.pi/64), quad_segs=16))
        if not checked.is_empty and checked.distance(LineString(fixed["xyMil"])) <= limit:
            raise ValueError("retained same-net track shortcut")


class _Transition:
    def __init__(self, legs, *, nets, line, mate_line, tune_line, spacing, max_offset, max_skew_mm, obstacles, min_overlap=0):
        ids = (line, mate_line)
        if (len(legs) != 2 or not all(legs) or isinstance(nets, str) or len(nets) != 2 or len(set(nets)) != 2
                or not all(isinstance(n, str) and n for n in nets) or tune_line not in ids
                or not _positive(spacing) or not _positive(max_offset)
                or type(min_overlap) not in (float, int) or not 0 <= min_overlap < math.inf
                or type(max_skew_mm) not in (float, int) or not 0 <= max_skew_mm < math.inf):
            raise ValueError("invalid transition constraints")
        self.legs, self.nets, self.rows = legs, nets, []
        self.spacing, self.limit, self.max_skew = spacing, max_offset, max_skew_mm
        self.min_overlap = min_overlap
        self.tune = ids.index(tune_line)
        seen = set()
        for leg, net, key in zip(legs, nets, ids, strict=True):
            for row in leg:
                a, b = map(_point, row["xyMil"])
                if (not isinstance(row["id"], str) or not row["id"] or row["id"] in seen or row.get("net", net) != net
                        or type(row["layer"]) is not int or row["layer"] not in (1, 2)
                        or not _positive(row["widthMil"]) or a == b):
                    raise ValueError("invalid source track")
                seen.add(row["id"])
            selected, = [r for r in leg if r["id"] == key]
            if selected["locked"] is not False or selected.get("enclosed"):
                raise ValueError("locked or hidden track")
            self.rows.append(selected)
        vias = [_via(leg) for leg in legs]
        self.before = _lengths(legs)
        self.width, self.layer = self.rows[0]["widthMil"], self.rows[0]["layer"]
        a, b = self.rows[self.tune]["xyMil"]
        axis = int(a[0] == b[0])
        origin = vias[self.tune]
        if (origin not in (tuple(a), tuple(b)) or self.before[self.tune] >= self.before[1-self.tune]
                or any(r["layer"] != self.layer or r["widthMil"] != self.width
                       or r["xyMil"][0][1-axis] != r["xyMil"][1][1-axis] for r in self.rows)):
            raise ValueError("expected parallel tracks and shorter via launch")
        self.axis = axis
        self.direction = 1 if max(a[axis], b[axis]) > origin[axis] else -1
        self.ends = [sorted(map(tuple, row["xyMil"]), key=lambda p: self.direction*p[axis]) for row in self.rows]
        self.starts = [start[1-axis] for start, _ in self.ends]
        self.pitch = abs(self.starts[0]-self.starts[1])
        self.lo = max(self.direction*p[axis] for p, _ in self.ends)
        self.hi = min(self.direction*q[axis] for _, q in self.ends)
        self.near = [list(_surroundings(obstacles, i, row, max_offset)) for i, row in enumerate(self.rows)]

    def generate(self, gap, lead, tail, chamfers, tune_lead, side):
        # Three 45-degree cuts each shorten a square corner by (2 - sqrt(2)) * c.
        delta = abs(self.before[0]-self.before[1])
        amplitude = round((delta + (2-math.sqrt(2))*sum(chamfers))*_GRID/2)/_GRID
        drift = round((self.pitch-self.width-gap)*_GRID/2)/_GRID
        if max(amplitude, drift) > self.limit or drift <= 0:
            raise ValueError("invalid transverse move")
        lines = []
        for j, ((start, end), row) in enumerate(zip(self.ends, self.rows, strict=True)):
            def point(axial, transverse):
                xy = (self.direction*axial, self.starts[j]+transverse)
                return xy[::-1] if self.axis else xy

            path = [start]
            if j == self.tune:
                a, b, c = chamfers
                x = self.direction*start[self.axis]
                h = x+tune_lead
                path.extend((point(x, side*(amplitude-a)), point(x+a, side*amplitude),
                             point(h-b, side*amplitude), point(h, side*(amplitude-b)),
                             point(h, side*c), point(h+c, 0)))
            u, v = self.lo+lead, self.hi-tail
            shift = math.copysign(drift, self.starts[1-j]-self.starts[j])
            path.extend((point(u, 0), point(u+drift, shift), point(v-drift, shift), point(v, 0), end))
            lines.extend(_segments(path, row, self.nets[j]))
        return lines

    def _read(self, i, group, anchor):
        row = self.rows[i]
        points = [anchor(row["xyMil"][0])]
        for s in group:
            if set(s) != {"x1", "y1", "x2", "y2", "net", "layer", "width"}:
                raise ValueError("invalid line schema")
            start = _point((s["x1"], s["y1"]))
            end = _point((s["x2"], s["y2"]))
            if (s["net"] != self.nets[i] or type(s["layer"]) is not int or s["layer"] != self.layer
                    or not _positive(s["width"]) or s["width"] != self.width
                    or start != points[-1] or start == end):
                raise ValueError("broken or mismatched transition line")
            points.append(end)
        if points[-1] != anchor(row["xyMil"][1]):
            raise ValueError("changed transition endpoint")
        for shape, limit, terminal in self.near[i]:
            checked = points[1:] if terminal == 0 else points[:-1] if terminal == -1 else points
            distance = LineString(checked).distance(shape)
            if terminal is not None and distance <= limit+_EPS:
                raise ValueError("same-net terminal shortcut")
            if distance < limit:
                raise ValueError("obstacle clearance violation")
            if i == self.tune and terminal is not None and points[terminal] == anchor(self.ends[i][0]):
                # The return arm must clear the launch via, including both copper radii.
                arm = points[3:] if terminal == 0 else points[:-3]
                if LineString(arm).distance(shape) < limit+self.spacing:
                    raise ValueError("return arm too close to launch")
        if points[0] != anchor(self.ends[i][0]):
            points.reverse()
        local = [(p[self.axis]*self.direction, p[1-self.axis]-points[0][1-self.axis]) for p in points]
        if max(abs(y) for _, y in local) > self.limit + _EPS:
            raise ValueError("offset exceeds budget")
        steps = [(u-x, v-y) for (x, y), (u, v) in pairwise(local)]
        inward = 1 if self.starts[i] < self.starts[1-i] else -1
        expected = [(1, 0), (1, inward), (1, 0), (1, -inward), (1, 0)]
        if i == self.tune:
            side = 1 if local[1][1] > 0 else -1
            expected = [(0, side), (1, side), (1, 0), (1, -side), (0, -side), (1, -side)] + expected
            if LineString(points[:2]).distance(LineString(points[3:])) < self.width+self.spacing:
                raise ValueError("insufficient tuning clearance")
        for (dx, dy), (x, y) in zip(steps, expected, strict=True):
            if dx*x + dy*y <= _EPS or abs(dx*y-dy*x) > _EPS:
                raise ValueError("reversed or non-45 degree segment")
        if abs(local[-5][1]) > _EPS or abs(local[-2][1]) > _EPS:
            raise ValueError("fan-in must join the original axis")
        return points, local

    def measure(self, lines, gap, *, editor_grid=False):
        if len(lines) != 16 or not _positive(gap) or gap < self.spacing:
            raise ValueError("invalid transition scope or target gap")
        counts = [11 if i == self.tune else 5 for i in (0, 1)]
        groups = (lines[:counts[0]], lines[counts[0]:])
        def anchor(p):
            return tuple(round(x, 4) for x in p) if editor_grid else tuple(p)

        final, trunks, indices, paths = [], [], [], []
        for i, group in enumerate(groups):
            points, local = self._read(i, group, anchor)
            paths.append(LineString(points))
            row = self.rows[i]
            _check_retained(self.legs[i], row, points)
            leg = [dict(r, xyMil=points) if r is row else r for r in self.legs[i]]
            # The graph joins a rounded LINE end to its imported node. Use
            # actual disk coordinates for every length and clearance below.
            if editor_grid:
                a, b = self.ends[i]
                _via([dict(r, xyMil=[a, *points[1:-1], b]) if r is row else r for r in self.legs[i]])
            else:
                _via(leg)
            final.append(leg)
            # In the common axial frame the normal is transverse. Measure both
            # finite projections even if one source runs in the opposite direction.
            trunks.append(local[-4:-2])
            indices.append(sum(counts[:i]) + (len(group)-3 if points[0] == anchor(row["xyMil"][0]) else 2))
            if i == self.tune:
                tune = local
        [(a, x), (b, u)], [(c, y), (d, v)] = trunks
        overlap = min(b, d)-max(a, c)
        left, right = [anchor(p)[1-self.axis] for p, _ in self.ends]
        normal = abs((left+x)-(right+y))-self.width
        if overlap <= _EPS or overlap < self.min_overlap-_EPS:
            raise ValueError("insufficient projected overlap")
        if (max(abs(a-c), abs(b-d), abs(x+y), abs(u+v)) > _EPS
                or abs(normal-gap) > _EPS):
            raise ValueError("mismatched symmetric fan-in or normal gap")
        if paths[0].distance(paths[1]) < self.width + gap - _EPS:
            raise ValueError("replacement below requested pair gap")
        minimum = min(LineString(p["xyMil"]).distance(LineString(q["xyMil"]))-(p["widthMil"]+q["widthMil"])/2
                      for p in final[0] for q in final[1] if p["layer"] == q["layer"])
        after = _lengths(final)
        skew = abs(after[0]-after[1])*MIL
        if minimum < self.spacing-_EPS:
            raise ValueError("pair clearance violation")
        if skew > self.max_skew:
            raise ValueError("length skew over budget")
        return dict(removeLines=[r["id"] for r in self.rows], segmentCounts=counts, trunkIndices=indices,
                    beforeMm=[v*MIL for v in self.before], afterMm=[v*MIL for v in after],
                    skewBeforeMm=abs(self.before[0]-self.before[1])*MIL, skewAfterMm=skew,
                    gapMil=gap, normalGapMil=normal, projectedOverlapMil=overlap, minPairGapMil=minimum,
                    uncoupledMm=[(v-overlap)*MIL for v in after], layer=self.layer,
                    leadMil=a-abs(x)-self.lo, tailMil=self.hi-b-abs(x),
                    tuneLeadMil=tune[4][0]-tune[0][0], offsetMil=tune[2][1],
                    side=1 if tune[2][1] > 0 else -1,
                    chamfersMil=[tune[j+1][0]-tune[j][0] for j in (1, 3, 5)])


def measure_transition(legs, lines, *, gap, editor_grid=False, **constraints):
    """Remeasure actual ordered line groups against the source, ignoring planner scores."""
    return _Transition(legs, **constraints).measure(lines, gap, editor_grid=editor_grid)


def transition_candidates(legs, *, gaps, leads, tails, chamfers, tune_leads, sides, **constraints):
    """Narrow a parallel window and tune the shorter trace at its via launch.

    Supply two complete native line inventories in nets order, verified against
    their pads, vias and stack. Select line and mate_line by ID. tune_line must
    select the shorter leg's via launch. Set spacing, max_offset and optional
    min_overlap in mil and max_skew_mm in mm.

    obstacles(i, row) yields (shape, keepout) without
    the two legs' tracks. Mark endpoint pads and vias (shape, radius, 'terminal').
    leads and tails reserve the low and high ends of the common axial span
    measured away from the launch. tune_leads locate the return arm from the via.
    Each chamfer triple controls the three 45-degree cutbacks. sides are signed
    transverse coordinate directions. Lengths exclude barrels and pad interiors
    beyond track endpoints. Only the projected common straight is counted.
    """
    pair = _Transition(legs, **constraints)
    if (not all((gaps, leads, tails, chamfers, tune_leads, sides))
            or any(type(s) is not int or s not in (-1, 1) for s in sides)
            or any(not isinstance(cuts, (list, tuple)) or len(cuts) != 3 or any(_ticks(c) <= 0 for c in cuts) for cuts in chamfers)
            or any(_ticks(x) <= 0 for group in (gaps, leads, tails, tune_leads) for x in group)):
        raise ValueError("invalid transition search ranges")
    result = []
    rejected = set()
    for choice in product(gaps, leads, tails, chamfers, tune_leads, sides):
        try:
            lines = pair.generate(*choice)
            measured = pair.measure(lines, choice[0])
            projected = editor_lines(lines)
            if projected != lines:
                editor_translation(lines, projected)
                pair.measure(projected, choice[0], editor_grid=True)
            result.append(dict(lines=lines, **measured))
        except ValueError as exc:
            rejected.add(str(exc))
    if not result:
        raise ValueError("no safe transition: " + ", ".join(sorted(rejected)))
    return result
