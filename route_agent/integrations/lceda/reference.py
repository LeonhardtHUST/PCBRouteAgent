"""Bounded reference-plane repair of one existing orthogonal track, in editor mil."""

import math
from itertools import pairwise

from shapely import LineString, Point, get_parts

_GRID = 10000  # LCEDA line export precision per mil.


def _ticks(value):
    if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 1e9:
        raise ValueError("invalid track coordinate or dimension")
    result = round(value * _GRID)
    if abs(result / _GRID - value) > 1e-9:
        raise ValueError("off-grid track coordinate or dimension")
    return result


def _continuous(axis, plane, radius):
    return plane.covers(axis) and plane.boundary.distance(axis) >= radius


def plan_detour(start, end, width, plane, *, step, max_offset, margin, max_extra, obstacles):
    """Keep endpoints fixed and shift the entire interval spanning the gaps.

    The caller supplies one connected reference island and (shape, keepout)
    pairs. Keepout includes obstacle radius and spacing, excluding track radius.
    """
    a, b = [tuple(map(_ticks, p)) for p in (start, end)]
    w, pitch, limit = map(_ticks, (width, step, max_offset))
    if (len(a) != 2 or len(b) != 2 or (a[0] == b[0]) == (a[1] == b[1])
            or not 0 < pitch <= limit <= w or limit // pitch > 512
            or _ticks(margin) < 0 or _ticks(max_extra) <= 0):
        raise ValueError("expected a bounded orthogonal detour")
    if plane.geom_type != "Polygon" or not plane.is_valid or plane.is_empty:
        raise ValueError("expected one connected reference island")
    axis = LineString([start, end])
    radius = width / 2
    if _continuous(axis, plane, radius):
        raise ValueError("already covered")
    if any(not _continuous(Point(p), plane, radius + margin) for p in (start, end)):
        raise ValueError("uncovered end cap")
    gaps = axis.difference(plane.buffer(-radius))
    # Erosion sets bend positions. The final check uses distances to the
    # original boundary, independent of erosion tessellation.
    risky = axis.difference(plane.buffer(-radius - margin))
    positions = [axis.project(Point(p)) for part in get_parts(risky) for p in part.coords]
    if not positions:
        raise ValueError("no resolvable gap")
    left = math.floor(min(positions) * _GRID) - w
    right = math.ceil(max(positions) * _GRID) + w
    k = int(a[0] == b[0])
    length = abs(b[k] - a[k])
    direction = 1 if b[k] > a[k] else -1

    def at(t, shift):
        p = list(a)
        p[k] += direction * t
        p[1-k] += shift
        return tuple(v / _GRID for v in p)

    nearby = []
    for shape, keepout in obstacles:
        if (shape.is_empty or not shape.is_valid or type(keepout) not in (float, int)
                or not 0 <= keepout < math.inf):
            raise ValueError("invalid obstacle")
        if axis.distance(shape) <= keepout + radius + max_offset:
            nearby.append((shape, keepout + radius))

    for d in range(pitch, limit + 1, pitch):
        if 2 * (math.sqrt(2) - 1) * d / _GRID > max_extra:
            break
        lo, hi = max(d + 1, left), min(length - d - 1, right)
        if lo >= hi:
            continue
        candidates = []
        for offset in (-d, d):
            points = [at(0, 0), at(lo-d, 0), at(lo, offset), at(hi, offset), at(hi+d, 0), at(length, 0)]
            path = LineString(points)
            if not _continuous(path, plane, radius + margin):
                continue
            if any(path.distance(shape) < spacing for shape, spacing in nearby):
                continue
            clearance = path.distance(plane.boundary) - radius
            candidates.append((clearance, points, path.length - axis.length))
        if candidates:
            clearance, points, extra = max(candidates)
            return dict(segments=[dict(x1=x, y1=y, x2=u, y2=v) for (x, y), (u, v) in pairwise(points)],
                        gapMil=gaps.length, gapCount=len(list(get_parts(gaps))),
                        offsetMil=points[2][1-k] - start[1-k], extraMil=extra, marginMil=clearance)
    raise ValueError("no safe reference detour within length and offset limits")
