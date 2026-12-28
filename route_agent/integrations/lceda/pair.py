"""Joint reference repair and length matching of two existing surface traces in mil."""

import math
from functools import cache
from itertools import pairwise, product

from shapely import LineString, Point, get_parts

from .reference import _GRID, _continuous, _ticks
from .repair import MIL

# Two 45-degree ramps replace two axial runs of the same projected length.
_GROWTH = 2 * (math.sqrt(2) - 1) / _GRID


def _bends(row, plane, margin, repair):
    """Place ramps around all gaps, or try three short tuning windows on clean copper."""
    a, b = [tuple(map(_ticks, point)) for point in row["xyMil"]]
    k = int(a[0] == b[0])
    if a[1-k] != b[1-k] or a == b or row["locked"] is not False:
        return
    length = abs(b[k]-a[k])
    width = _ticks(row["widthMil"])
    radius = row["widthMil"]/2
    if repair:
        axis = LineString(row["xyMil"])
        gaps = axis.difference(plane.buffer(-radius))
        risky = axis.difference(plane.buffer(-radius-margin))
        positions = [axis.project(Point(p)) for part in get_parts(risky) for p in part.coords]
        if not positions:
            return
        windows = [(math.floor(min(positions)*_GRID)-width, math.ceil(max(positions)*_GRID)+width)]
        gap, count = gaps.length, len(get_parts(gaps))
    else:
        windows = [(center-width, center+width) for center in (length//2, length//4, 3*length//4)]
        gap, count = 0, 0

    def at(distance, shift):
        point = list(a)
        point[k] += distance if b[k] > a[k] else -distance
        point[1-k] += shift
        return tuple(v/_GRID for v in point)

    def paths(offset):
        d = abs(offset)
        for start, end in windows:
            if start-d >= width and length-end-d >= width:
                yield LineString([at(0, 0), at(start-d, 0), at(start, offset),
                                  at(end, offset), at(end+d, 0), at(length, 0)])

    return paths, gap, count


def _rank(changes, difference, gap):
    """Prefer fewer edits, less skew, then more clearance and nearby parallel runs."""
    edited = [c for c in changes if c]
    centers = [c["segments"][2] for c in edited]
    together = (len(centers) == 2 and len({p["x1"] == p["x2"] for p in centers}) == 1
                and changes[0]["offsetMil"] * changes[1]["offsetMil"] > 0)
    runs = [LineString([(p["x1"], p["y1"]), (p["x2"], p["y2"])]) for p in centers]
    return (len(edited), difference, -min(c["marginMil"] for c in edited), -gap,
            not together, runs[0].distance(runs[-1]))


def plan_pair(legs, plane, *, obstacles, spacing, step, max_offset, margin, max_extra, max_skew_mm):
    """Search pairs of five-line edits on two verified terminal paths.

    Each leg is a sequence of native line rows with a lock flag. obstacles(i, row)
    supplies (shape, keepout) for surrounding copper, excluding the other leg's
    tracks. Those are checked together in their final positions.
    """
    pitch, limit = _ticks(step), _ticks(max_offset)
    if (len(legs) != 2 or not all(legs) or not 0 < pitch <= limit or limit//pitch > 512
            or _ticks(margin) < 0 or _ticks(max_extra) <= 0
            or any(type(x) not in (float, int) or not 0 <= x < math.inf for x in (spacing, max_skew_mm))
            or spacing == 0 or plane.geom_type != "Polygon" or plane.is_empty or not plane.is_valid):
        raise ValueError("invalid pair constraints or reference island")
    axes = [[LineString(r["xyMil"]) for r in rows] for rows in legs]
    lengths = [math.fsum(axis.length for axis in lines) for lines in axes]
    gaps = []
    for rows, lines in zip(legs, axes, strict=True):
        missing = [i for i, (row, axis) in enumerate(zip(rows, lines, strict=True))
                   if not _continuous(axis, plane, row["widthMil"]/2)]
        if len(missing) > 1:
            raise ValueError("multiple tracks with gaps on one leg")
        gaps.append(missing)
    skew = abs(lengths[0]-lengths[1])*MIL
    if not any(gaps) and skew <= max_skew_mm:
        raise ValueError("pair already covered and matched")

    @cache
    def prepare(i, j):
        row, axis = legs[i][j], axes[i][j]
        # Off-grid imported tracks still count toward lengths and spacing.
        if row["locked"] is not False or limit > _ticks(row["widthMil"]):
            return None
        bend = _bends(row, plane, margin, bool(gaps[i]))
        if bend is None:
            return None
        radius = row["widthMil"]/2
        nearby = []
        for shape, clearance in obstacles(i, row):
            if (shape.is_empty or not shape.is_valid or type(clearance) not in (int, float)
                    or not 0 <= clearance < math.inf):
                raise ValueError("invalid obstacle")
            if axis.distance(shape) <= clearance+radius+max_offset:
                nearby.append((shape, clearance+radius))
        return *bend, nearby

    def choices(i, d):
        if d == 0:
            if not gaps[i]:
                yield None, axes[i], lengths[i]
            return
        for j in gaps[i] or range(len(legs[i])):
            prepared = prepare(i, j)
            if prepared is None:
                continue
            paths, gap, count, nearby = prepared
            row = legs[i][j]
            radius = row["widthMil"]/2
            for offset in (-d, d):
                for path in paths(offset):
                    if not _continuous(path, plane, radius+margin):
                        continue
                    if any(path.distance(shape) < keepout for shape, keepout in nearby):
                        continue
                    lines = axes[i].copy()
                    lines[j] = path
                    length = math.fsum(line.length for line in lines)
                    change = dict(id=row["id"], widthMil=row["widthMil"], offsetMil=offset/_GRID, gapCount=count, gapMil=gap,
                                  marginMil=path.distance(plane.boundary)-radius, extraMil=length-lengths[i],
                                  segments=[dict(x1=x, y1=y, x2=u, y2=v) for (x, y), (u, v) in pairwise(path.coords)])
                    yield change, lines, length

    # Vary the leg with a gap first. When both are clean, keep the longer leg fixed.
    a = 0 if gaps[0] else 1
    if not any(gaps):
        a = 0 if lengths[0] > lengths[1] else 1
    b = 1-a
    bound = min(limit, math.floor(max_extra/_GROWTH))
    steps = range(pitch, bound+1, pitch)
    best = None
    for d in (steps if gaps[a] else [0]):
        # The other leg may need a fraction of the search pitch. Include the
        # nearest editor tick as well as regular pitches within the length budget.
        target = (lengths[a] + d*_GROWTH - lengths[b])/_GROWTH
        offsets = {0, *steps, min(bound, max(1, math.floor(target))), min(bound, max(1, math.ceil(target)))}
        offsets = sorted(n for n in offsets if abs(n-target)*_GROWTH*MIL <= max_skew_mm+1e-12)
        if not offsets:
            continue
        first = list(choices(a, d))
        if not first:
            continue
        for n in offsets:
            for candidate, second in product(first, choices(b, n)):
                changes, paths, after = zip(*((candidate, second) if a == 0 else (second, candidate)))
                difference = abs(after[0]-after[1])*MIL
                if difference > max_skew_mm or len({c["widthMil"] for c in changes if c}) > 1:
                    continue
                gap = min(x.distance(y)-(u["widthMil"]+v["widthMil"])/2
                          for x, u in zip(paths[0], legs[0]) for y, v in zip(paths[1], legs[1]))
                if gap < spacing:
                    continue
                score = _rank(changes, difference, gap)
                if best is None or score < best[0]:
                    best = score, dict(changes=changes, beforeMm=[x*MIL for x in lengths],
                                       afterMm=[x*MIL for x in after], skewBeforeMm=skew,
                                       skewAfterMm=difference, minPairGapMil=gap)
        if best:
            return best[1]
    raise ValueError("no safe pair within offset, length and skew budgets")
