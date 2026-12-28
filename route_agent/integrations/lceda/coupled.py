"""Constant-gap, paired five-segment detours on the native editor grid."""

import math
from itertools import pairwise

from shapely import LineString, MultiLineString, line_merge

from .pair import _GROWTH, plan_pair
from .reference import _GRID, _continuous, _ticks
from .repair import MIL


def _measure(points, pitch, gap):
    """Check common normals to the finite segments in local axial coordinates."""
    gaps, overlaps = [], []
    for ((x, y), (u, v)), ((r, s), (t, w)) in zip(*map(pairwise, points), strict=True):
        slope = (v-y)//(u-x)
        scale = math.hypot(1, slope)*_GRID
        # Dot with the common tangent (1, slope), then with its normal (-slope, 1).
        overlap = min(u+slope*v, t+slope*w)-max(x+slope*y, r+slope*s)
        error = abs((s-y)-slope*(r-x))/scale-pitch/_GRID
        if overlap <= 0 or abs(error) > .0002+1e-12:
            raise ValueError("no normal overlap or mismatched gap")
        gaps.append(gap+error)
        overlaps.append(overlap/scale)
    return gaps, overlaps


def _paths(rows, offset, start, end, gap, before, tune):
    """Build both traces in increasing axial order, then restore source directions."""
    (a, b), (c, d) = [[tuple(map(_ticks, xy)) for xy in r["xyMil"]] for r in rows]
    axis = int(a[0] == b[0])
    side = 1-axis
    width = _ticks(rows[0]["widthMil"])
    drift, lo, hi = map(_ticks, (offset, start, end))
    pitch = abs(c[side]-a[side])
    if (rows[0].get("layer") != rows[1].get("layer")
            or a[side] != b[side] or c[side] != d[side] or pitch != width+_ticks(gap)
            or rows[0]["widthMil"] != rows[1]["widthMil"] or not 0 < abs(drift) <= width):
        raise ValueError("expected matching parallel tracks, gap and bounded offset")

    direction = 1 if drift > 0 else -1
    peak = min(width, abs(drift)+tune)
    amplitudes = [peak, peak]
    amplitudes[int(before[1] > before[0])] -= tune

    # A 45-degree ramp needs a line intercept difference of pitch * sqrt(2).
    # Round outward and account for the unequal excursions in the plateau bounds.
    shift = math.isqrt(2*pitch*pitch)+1-pitch
    if drift*(c[side]-a[side]) < 0:
        shift = -shift
    shift += amplitudes[0]-amplitudes[1]
    points = []
    for (p, q), delta, amp in zip(((a, b), (c, d)), (0, shift), amplitudes, strict=True):
        left, right = sorted((p[axis], q[axis]))
        u, v = lo-delta, hi+delta
        if min(u-amp-left, v-u, right-v-amp) < width:
            raise ValueError("bend window outside the track or too short")
        y, z = p[side], p[side]+direction*amp
        points.append([(left, y), (u-amp, y), (u, z), (v, z), (v+amp, y), (right, y)])

    gaps, overlaps = _measure(points, pitch, gap)
    if a[axis] > b[axis]:
        points[0].reverse()
        gaps.reverse()
        overlaps.reverse()
    if c[axis] > d[axis]:
        points[1].reverse()
    paths = [LineString([(p[axis]/_GRID, p[side]/_GRID) for p in leg]) for leg in points]
    return paths, gaps, overlaps, shift/_GRID, [direction*amp/_GRID for amp in amplitudes]


def plan_coupled(legs, plane, *, obstacles, spacing, line, mate_line, offset, start, end,
                 gap, margin, max_skew_mm=.00001):
    """Move two covered tracks together. start/end bound leg one's plateau in axial mil."""
    if (len(legs) != 2 or not all(legs) or not line or not mate_line or line == mate_line
            or _ticks(margin) < 0 or _ticks(gap) <= 0
            or type(spacing) not in (float, int) or not 0 < spacing <= gap
            or type(max_skew_mm) not in (float, int) or not 0 <= max_skew_mm < math.inf
            or plane.geom_type != "Polygon" or plane.is_empty or not plane.is_valid):
        raise ValueError("invalid coupled detour constraints or reference island")
    rows = []
    for leg, key in zip(legs, (line, mate_line), strict=True):
        row, = [r for r in leg if r["id"] == key]
        if row["locked"] is not False:
            raise ValueError("locked or unsupported original track")
        rows.append(row)

    axes = [[LineString(r["xyMil"]) for r in leg] for leg in legs]
    before = [math.fsum(a.length for a in side)*MIL for side in axes]
    for side, leg in zip(axes, legs, strict=True):
        for axis, row in zip(side, leg, strict=True):
            if not _continuous(axis, plane, row["widthMil"]/2):
                raise ValueError("original path lacks complete reference coverage")

    # The closest length match may narrow the gap or hit an obstacle.
    # Try less compensation down to equal excursions, without changing the budget.
    best = min(2, _ticks(rows[0]["widthMil"])-1, round(abs(before[0]-before[1])/(_GROWTH*MIL)))
    if best < 0:
        raise ValueError("invalid track width")
    for tune in range(best, -1, -1):
        try:
            paths = _paths(rows, offset, start, end, gap, before, tune)
            return _check(legs, rows, axes, before, paths, plane, obstacles, margin, spacing, gap, max_skew_mm)
        except ValueError:
            if not tune:
                raise


def _check(legs, rows, axes, before, paths, plane, obstacles, margin, spacing, gap, max_skew_mm):
    paths, gaps, overlaps, shift, offsets = paths
    axes = [list(side) for side in axes]
    changes = []
    for i, (row, path) in enumerate(zip(rows, paths, strict=True)):
        radius = row["widthMil"]/2
        if not _continuous(path, plane, radius+margin):
            raise ValueError("insufficient reference margin")
        for shape, clearance in obstacles(i, row):
            if (shape.is_empty or not shape.is_valid or type(clearance) not in (int, float)
                    or not 0 <= clearance < math.inf):
                raise ValueError("invalid obstacle")
            if path.distance(shape) < clearance+radius:
                raise ValueError("obstacle clearance violation")
        j = legs[i].index(row)
        changes.append(dict(id=row["id"], widthMil=row["widthMil"], offsetMil=offsets[i], gapCount=0, gapMil=0,
                            marginMil=path.distance(plane.boundary)-radius, extraMil=path.length-axes[i][j].length,
                            segments=[dict(x1=x, y1=y, x2=u, y2=v) for (x, y), (u, v) in pairwise(path.coords)]))
        axes[i][j] = path
    after = [math.fsum(a.length for a in side)*MIL for side in axes]
    skew = abs(after[0]-after[1])
    minimum = min(x.distance(y)-(u["widthMil"]+v["widthMil"])/2
                  for x, u in zip(axes[0], legs[0]) for y, v in zip(axes[1], legs[1]))
    if minimum < max(spacing, gap-.0002)-1e-10 or skew > max_skew_mm:
        raise ValueError("pair gap narrowed or length skew over budget")
    return dict(changes=changes, beforeMm=before, afterMm=after, skewBeforeMm=abs(before[0]-before[1]),
                skewAfterMm=skew, minPairGapMil=minimum, normalGapsMil=gaps,
                projectedOverlapsMil=overlaps, axialShiftMil=shift)


def plan_matched(legs, plane, *, fanouts, step, max_offset, max_extra, obstacles, spacing,
                 line, mate_line, margin, max_skew_mm, **bend):
    """Allow one separate fanout trim before a constant-gap trunk edit.

    The caller supplies eligible uncoupled segment IDs. Return both scopes
    separately: a saved trim must be re-read before issuing a trunk request.
    """
    if set(fanouts) & {line, mate_line}:
        raise ValueError("cannot tune a coupled segment as fanout")
    lengths = [math.fsum(LineString(row["xyMil"]).length for row in leg)*MIL for leg in legs]
    edits = []
    if abs(lengths[0]-lengths[1]) > max_skew_mm + 2*_GROWTH*MIL:
        allowed = [[dict(row, locked=row["locked"] or row["id"] not in fanouts)
                    for row in leg] for leg in legs]
        tuned = plan_pair(allowed, plane, obstacles=obstacles, spacing=max(spacing, bend["gap"]-.0002), step=step,
                          max_offset=max_offset, max_extra=max_extra, margin=margin, max_skew_mm=max_skew_mm)
        edits = [r for r in tuned["changes"] if r]
        if len(edits) != 1 or edits[0]["id"] not in fanouts:
            raise ValueError("unexpected fanout change")
        legs = [[dict(row, xyMil=_vertices(edits[0]), locked=True) if row["id"] == edits[0]["id"] else row
                 for row in leg] for leg in legs]
    plan = plan_coupled(legs, plane, obstacles=obstacles, spacing=spacing, line=line, mate_line=mate_line,
                        margin=margin, max_skew_mm=max_skew_mm, **bend)
    for leg, change in zip(legs, plan["changes"], strict=True):
        path = line_merge(MultiLineString([_vertices(change) if r["id"] == change["id"] else r["xyMil"]
                                           for r in leg]))
        if not isinstance(path, LineString) or not path.is_simple or path.is_closed:
            raise ValueError("branched or intersecting compensated path")
    return dict(fanout=edits, coupled=plan, originalMm=lengths)


def _vertices(change):
    lines = change["segments"]
    return [(lines[0]["x1"], lines[0]["y1"])] + [(r["x2"], r["y2"]) for r in lines]
