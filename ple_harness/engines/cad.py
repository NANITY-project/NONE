"""Engine 2: geometry and CAD checking. Exact arithmetic on dimensions, clearances, clashes and drawing files.

Everything reports the SIGNED deviation, not only pass/fail, so a 1 mm miss shows up as a 1 mm miss.
Standard library only. File readers: ASCII DXF (LINE, LWPOLYLINE, POLYLINE, CIRCLE, ARC, TEXT/MTEXT, INSERT, DIMENSION)
and STL (binary or ASCII). Inputs of type file are paths the toolbox resolves to a local copy before calling.
"""
from __future__ import annotations

import json
import math
import re
import struct
from pathlib import Path

from .core import I, R, calc, g6, need, nonneg, positive

D = "cad"
Vec = tuple


# ------------------------------------------------------------------------------------- vector helpers
def _sub(a: Vec, b: Vec) -> Vec:
    return tuple(x - y for x, y in zip(a, b))


def _dot(a: Vec, b: Vec) -> float:
    return sum(x * y for x, y in zip(a, b))


def _norm(a: Vec) -> float:
    return math.sqrt(_dot(a, a))


def _pt(p) -> Vec:
    v = tuple(float(x) for x in p)
    need(len(v) in (2, 3), "points need 2 or 3 coordinates")
    return v + (0.0,) if len(v) == 2 else v


def seg_seg_distance(p1: Vec, q1: Vec, p2: Vec, q2: Vec) -> float:
    """Minimum distance between segments p1-q1 and p2-q2 in 3D (Ericson, Real-Time Collision Detection)."""
    d1, d2, r = _sub(q1, p1), _sub(q2, p2), _sub(p1, p2)
    a, e, f = _dot(d1, d1), _dot(d2, d2), _dot(d2, r)
    eps = 1e-12
    if a <= eps and e <= eps:
        return _norm(r)
    if a <= eps:
        s, t = 0.0, max(0.0, min(1.0, f / e))
    else:
        c = _dot(d1, r)
        if e <= eps:
            t, s = 0.0, max(0.0, min(1.0, -c / a))
        else:
            b = _dot(d1, d2)
            den = a * e - b * b
            s = max(0.0, min(1.0, (b * f - c * e) / den)) if den > eps else 0.0
            t = (b * s + f) / e
            if t < 0.0:
                t, s = 0.0, max(0.0, min(1.0, -c / a))
            elif t > 1.0:
                t, s = 1.0, max(0.0, min(1.0, (b - c) / a))
    c1 = tuple(p + s * d for p, d in zip(p1, d1))
    c2 = tuple(p + t * d for p, d in zip(p2, d2))
    return _norm(_sub(c1, c2))


# ------------------------------------------------------------------------------------- dimensions
@calc("dimension_check", D, "Compare measured dimensions to required values",
      "Signed deviation of each measured dimension from its required value, flagged against its tolerance. Reports misses of any size.",
      "deviation = actual - required; pass if |deviation| <= tol (default 0 = exact to 1e-9)",
      [I("items", "list", "[[name, actual, required, tol], ...]", "tol is the allowed absolute deviation in the same unit (0 for exact)")],
      "same as items", "drawing tolerance practice (ASME Y14.5 style)", "any check that a drawing or model number matches the spec, to the millimetre",
      "reports signed deviation so rounding and unit slips (25 vs 25.4, 1 in vs 1 mm) are visible; no unit conversion is done", ("dimension", "tolerance", "deviation", "mm", "drawing", "check", "off by"))
def dimension_check(items: list) -> dict:
    need(items, "items is empty")
    rows, bad, worst = [], [], 0.0
    for it in items:
        need(len(it) == 4, "each item must be [name, actual, required, tol]")
        name, act, req, tol = it[0], float(it[1]), float(it[2]), float(it[3])
        nonneg(tol=tol)
        dev = act - req
        ok = abs(dev) <= max(tol, 1e-9)
        rows.append(f"{name}: actual {g6(act)}, required {g6(req)}, deviation {dev:+.6g} (tol {g6(tol)}) {'ok' if ok else 'FAIL'}")
        worst = max(worst, abs(dev))
        if not ok:
            bad.append(f"{name} off by {dev:+.6g}")
    return R(worst, "same as items", rows, bad, passed=not bad, failures=bad)


@calc("clearance_check", D, "Axis-aligned box clearance and overlap",
      "Minimum gap (or overlap depth) between two axis-aligned boxes.",
      "gap_axis = max(min2 - max1, min1 - max2); distance = sqrt(sum(max(gap_axis, 0)^2)); overlap if all gap_axis < 0",
      [I("box_a", "list", "[xmin, ymin, zmin, xmax, ymax, zmax]", "first box"), I("box_b", "list", "same", "second box"),
       I("required", "num", "same", "minimum clearance required", 0.0)],
      "same as boxes", "geometry", "equipment clearances, working space, setbacks, clash screening", "boxes only: for rotated or curved items use cylinder_clearance or mesh_clash_aabb", ("clearance", "clash", "overlap", "box", "setback", "working space"))
def clearance_check(box_a: list, box_b: list, required: float) -> dict:
    need(len(box_a) == 6 and len(box_b) == 6, "boxes need 6 numbers")
    a, b = [float(x) for x in box_a], [float(x) for x in box_b]
    need(all(a[k] <= a[k + 3] and b[k] <= b[k + 3] for k in range(3)), "min must not exceed max on any axis")
    gaps = [max(b[k] - a[k + 3], a[k] - b[k + 3]) for k in range(3)]
    if all(g < 0 for g in gaps):
        depth = -max(gaps)
        return R(-depth, "same", [f"boxes overlap by {g6(depth)} (smallest penetration axis)"], ["boxes overlap"], passed=False, overlap=True)
    dist = math.sqrt(sum(max(g, 0.0) ** 2 for g in gaps))
    ok = dist >= required
    return R(dist, "same", [f"gap per axis {[round(g, 6) for g in gaps]}; distance {g6(dist)}; required {g6(required)}"],
             [] if ok else [f"clearance {g6(dist)} is {g6(required - dist)} short of {g6(required)}"], passed=ok, overlap=False)


@calc("cylinder_clearance", D, "Clearance between pipe, duct or conduit runs",
      "Minimum surface-to-surface clearance between two straight runs given centreline end points and outer radii (insulation included).",
      "gap = distance(segment1, segment2) - r1 - r2; negative means a clash",
      [I("a_start", "list", "[x, y, z]", "run A start"), I("a_end", "list", "[x, y, z]", "run A end"), I("a_radius", "num", "same", "run A outer radius incl. insulation"),
       I("b_start", "list", "[x, y, z]", "run B start"), I("b_end", "list", "[x, y, z]", "run B end"), I("b_radius", "num", "same", "run B outer radius incl. insulation"),
       I("required", "num", "same", "required minimum clearance", 0.0)],
      "same as inputs", "geometry", "clash-free routing of pipes, ducts, cable tray and conduits", "round sections only: model rectangular ducts by a bounding cylinder (conservative) or with clearance_check boxes", ("clash", "pipe", "duct", "routing", "clearance", "mep", "coordination", "conduit"))
def cylinder_clearance(a_start: list, a_end: list, a_radius: float, b_start: list, b_end: list, b_radius: float, required: float) -> dict:
    nonneg(a_radius=a_radius, b_radius=b_radius, required=required)
    d = seg_seg_distance(_pt(a_start), _pt(a_end), _pt(b_start), _pt(b_end))
    gap = d - a_radius - b_radius
    ok = gap >= required
    return R(gap, "same", [f"centreline distance {g6(d)}; radii {g6(a_radius)} + {g6(b_radius)}; surface gap {g6(gap)}"],
             [] if ok else [f"gap {g6(gap)} is below the required {g6(required)}"], passed=ok, clash=gap < 0, centreline_distance=d)


@calc("run_clash_matrix", D, "Pairwise clash check for many pipe/duct runs",
      "Checks every pair of runs (polylines with radii) and lists clashes and clearance violations.",
      "for every pair of segments: gap = segment distance - r1 - r2; report pairs below the required clearance",
      [I("runs", "list", "[{name, radius, points: [[x,y,z],...]}, ...]", "each run is a polyline with an outer radius"), I("required", "num", "same", "minimum clearance", 0.0),
       I("skip_same_run", "bool", "-", "ignore segments of the same run", True)],
      "same as inputs", "geometry", "whole-model routing coordination", "adjacent runs that connect at a node are reported as clashes at the joint unless they are the same run", ("clash", "routing", "coordination", "matrix", "pipes", "ducts", "mep"))
def run_clash_matrix(runs: list, required: float, skip_same_run: bool) -> dict:
    segs = []
    for r in runs:
        need(isinstance(r, dict) and "points" in r and "radius" in r, "each run needs name, radius and points")
        pts = [_pt(p) for p in r["points"]]
        need(len(pts) >= 2, f"run {r.get('name')} needs at least two points")
        for p, q in zip(pts, pts[1:]):
            segs.append((r.get("name", "?"), float(r["radius"]), p, q))
    bad, worst = [], float("inf")
    for i in range(len(segs)):
        for j in range(i + 1, len(segs)):
            if skip_same_run and segs[i][0] == segs[j][0]:
                continue
            gap = seg_seg_distance(segs[i][2], segs[i][3], segs[j][2], segs[j][3]) - segs[i][1] - segs[j][1]
            worst = min(worst, gap)
            if gap < required:
                bad.append(f"{segs[i][0]} / {segs[j][0]}: gap {gap:+.6g} (required {g6(required)})")
    shown = bad[:25] + ([f"... {len(bad) - 25} more"] if len(bad) > 25 else [])
    return R(worst if worst != float("inf") else 0.0, "same", [f"{len(segs)} segments checked; {len(bad)} violation(s)"], shown, passed=not bad, violations=len(bad))


# ------------------------------------------------------------------------------------- 2D geometry
@calc("polygon_properties", D, "Area, perimeter and centroid of a polygon",
      "Shoelace area, perimeter, centroid and orientation of a simple polygon.",
      "A = 1/2 sum(x_i y_{i+1} - x_{i+1} y_i); centroid by the shoelace moments",
      [I("points", "list", "[[x, y], ...]", "vertices in order (closed automatically)")],
      "area units", "computational geometry", "site area, floor area, footprint, setback areas", "simple (non self-intersecting) polygons only", ("polygon", "area", "perimeter", "centroid", "footprint", "site"))
def polygon_properties(points: list) -> dict:
    p = [(float(x), float(y)) for x, y, *_ in points]
    need(len(p) >= 3, "need at least 3 points")
    a2 = cx = cy = per = 0.0
    for k in range(len(p)):
        x1, y1 = p[k]
        x2, y2 = p[(k + 1) % len(p)]
        cr = x1 * y2 - x2 * y1
        a2 += cr
        cx += (x1 + x2) * cr
        cy += (y1 + y2) * cr
        per += math.hypot(x2 - x1, y2 - y1)
    need(abs(a2) > 1e-12, "polygon has zero area")
    a = a2 / 2
    return R(abs(a), "area units", [f"area {g6(abs(a))}; perimeter {g6(per)}; centroid ({g6(cx / (6 * a))}, {g6(cy / (6 * a))})"],
             perimeter=per, centroid_x=cx / (6 * a), centroid_y=cy / (6 * a), counter_clockwise=a > 0)


@calc("point_in_polygon", D, "Is a point inside a polygon",
      "Ray-casting test, with boundary detection.",
      "even-odd rule; boundary points are reported separately",
      [I("point", "list", "[x, y]", "query point"), I("polygon", "list", "[[x, y], ...]", "polygon vertices"), I("tol", "num", "same", "boundary tolerance", 1e-9)],
      "bool", "computational geometry", "is equipment inside a setback, is a point on the site", "", ("polygon", "inside", "setback", "boundary", "site"))
def point_in_polygon(point: list, polygon: list, tol: float) -> dict:
    px, py = float(point[0]), float(point[1])
    poly = [(float(x), float(y)) for x, y, *_ in polygon]
    need(len(poly) >= 3, "need at least 3 vertices")
    inside = False
    for k in range(len(poly)):
        x1, y1 = poly[k]
        x2, y2 = poly[(k + 1) % len(poly)]
        dx, dy = x2 - x1, y2 - y1
        L2 = dx * dx + dy * dy
        t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / L2))
        if math.hypot(px - (x1 + t * dx), py - (y1 + t * dy)) <= tol:
            return R(True, "bool", ["point is on the boundary"], on_boundary=True)
        if (y1 > py) != (y2 > py) and px < (x2 - x1) * (py - y1) / (y2 - y1) + x1:
            inside = not inside
    return R(inside, "bool", [f"point is {'inside' if inside else 'outside'}"], on_boundary=False)


@calc("point_to_polygon_distance", D, "Distance from a point to a polygon boundary",
      "Shortest distance from a point to the polygon edges (for setbacks and offsets).",
      "min over edges of point-segment distance",
      [I("point", "list", "[x, y]", "point"), I("polygon", "list", "[[x, y], ...]", "polygon vertices")],
      "same as inputs", "computational geometry", "distance to property line, offset checks", "", ("distance", "setback", "property line", "offset", "polygon"))
def point_to_polygon_distance(point: list, polygon: list) -> dict:
    p = _pt(point)
    poly = [_pt(v) for v in polygon]
    need(len(poly) >= 3, "need at least 3 vertices")
    d = min(seg_seg_distance(p, p, poly[k], poly[(k + 1) % len(poly)]) for k in range(len(poly)))
    return R(d, "same", [f"distance {g6(d)}"])


# ------------------------------------------------------------------------------------- file readers
def _dxf_pairs(text: str) -> list[tuple[int, str]]:
    lines = text.splitlines()
    out = []
    for k in range(0, len(lines) - 1, 2):
        try:
            out.append((int(lines[k].strip()), lines[k + 1].strip()))
        except ValueError:
            continue
    return out


def parse_dxf(text: str) -> dict:
    """Parse the ENTITIES section of an ASCII DXF into simple dicts."""
    pairs = _dxf_pairs(text)
    start = next((k for k, (c, v) in enumerate(pairs) if c == 2 and v == "ENTITIES"), None)
    need(start is not None, "no ENTITIES section: not an ASCII DXF (binary DXF is not supported)")
    ents: list[dict] = []
    cur: dict | None = None
    in_poly = False
    k = start + 1
    unit_code = next((int(v) for c, v in pairs if c == 70 and False), None)
    while k < len(pairs):
        c, v = pairs[k]
        k += 1
        if c == 0:
            if v == "ENDSEC":
                break
            if v == "SEQEND":
                in_poly = False
                cur = None
                continue
            if v == "VERTEX" and ents and ents[-1]["type"] == "POLYLINE":
                cur = {"type": "VERTEX", "layer": "", "data": []}
                ents[-1].setdefault("vertices", []).append(cur)
                continue
            cur = {"type": v, "layer": "0", "data": [], "pts": []}
            ents.append(cur)
            in_poly = v == "POLYLINE"
            continue
        if cur is None:
            continue
        cur["data"].append((c, v))
    for e in ents:
        e["layer"] = next((v for c, v in e["data"] if c == 8), "0")
        _decode(e)
    # measurement units from the header
    hdr = next((k2 for k2, (c, v) in enumerate(pairs) if c == 9 and v == "$INSUNITS"), None)
    units = int(pairs[hdr + 1][1]) if hdr is not None and hdr + 1 < len(pairs) else 0
    return {"entities": ents, "insunits": units}


def _f(e: dict, code: int, default: float = 0.0) -> float:
    for c, v in e["data"]:
        if c == code:
            try:
                return float(v)
            except ValueError:
                return default
    return default


def _decode(e: dict) -> None:
    t = e["type"]
    if t == "LINE":
        e["start"] = (_f(e, 10), _f(e, 20), _f(e, 30))
        e["end"] = (_f(e, 11), _f(e, 21), _f(e, 31))
    elif t in ("CIRCLE", "ARC"):
        e["center"] = (_f(e, 10), _f(e, 20), _f(e, 30))
        e["radius"] = _f(e, 40)
        if t == "ARC":
            e["a0"], e["a1"] = _f(e, 50), _f(e, 51)
    elif t == "LWPOLYLINE":
        xs = [float(v) for c, v in e["data"] if c == 10]
        ys = [float(v) for c, v in e["data"] if c == 20]
        e["points"] = list(zip(xs, ys))
        e["closed"] = bool(int(next((v for c, v in e["data"] if c == 70), "0")) & 1)
    elif t == "POLYLINE":
        e["closed"] = bool(int(next((v for c, v in e["data"] if c == 70), "0")) & 1)
        e["points"] = [(_f(v, 10), _f(v, 20)) for v in e.get("vertices", [])]
    elif t in ("TEXT", "MTEXT"):
        e["text"] = next((v for c, v in e["data"] if c == 1), "")
        e["insert"] = (_f(e, 10), _f(e, 20), _f(e, 30))
    elif t == "INSERT":
        e["block"] = next((v for c, v in e["data"] if c == 2), "")
        e["insert"] = (_f(e, 10), _f(e, 20), _f(e, 30))
        e["scale"] = (_f(e, 41, 1.0), _f(e, 42, 1.0), _f(e, 43, 1.0))
        e["rotation"] = _f(e, 50)
    elif t == "DIMENSION":
        e["measurement"] = _f(e, 42)
        e["text"] = next((v for c, v in e["data"] if c == 1), "")
        e["def_point"] = (_f(e, 10), _f(e, 20), _f(e, 30))


def _entity_len(e: dict) -> float:
    t = e["type"]
    if t == "LINE":
        return _norm(_sub(e["end"], e["start"]))
    if t == "CIRCLE":
        return 2 * math.pi * e["radius"]
    if t == "ARC":
        sweep = (e["a1"] - e["a0"]) % 360.0
        return math.radians(sweep) * e["radius"]
    if t in ("LWPOLYLINE", "POLYLINE"):
        p = e["points"]
        tot = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(p, p[1:]))
        if e["closed"] and len(p) > 2:
            tot += math.hypot(p[0][0] - p[-1][0], p[0][1] - p[-1][1])
        return tot
    return 0.0


def _entity_bbox(e: dict):
    t = e["type"]
    if t == "LINE":
        pts = [e["start"][:2], e["end"][:2]]
    elif t in ("CIRCLE", "ARC"):
        cx, cy, r = e["center"][0], e["center"][1], e["radius"]
        pts = [(cx - r, cy - r), (cx + r, cy + r)]
    elif t in ("LWPOLYLINE", "POLYLINE"):
        pts = e["points"]
    elif t in ("TEXT", "MTEXT", "INSERT"):
        pts = [e["insert"][:2]]
    else:
        return None
    if not pts:
        return None
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


UNIT_NAMES = {0: "unitless", 1: "inch", 2: "foot", 4: "mm", 5: "cm", 6: "m"}


@calc("dxf_summary", D, "Summarise an ASCII DXF drawing",
      "Entity counts by type and layer, drawing extents, drawing units, text strings and dimension values.",
      "parse ENTITIES; extents from entity bounding boxes",
      [I("path", "file", "-", "path of the .dxf file"), I("layer", "str", "-", "limit to one layer ('' for all)", "")],
      "entities", "DXF reference (ASCII)", "first look at any drawing deliverable, extents and scale checks", "binary DXF and external block references are not read; INSERT contents are not expanded", ("dxf", "drawing", "cad", "layers", "extents", "summary"))
def dxf_summary(path: str, layer: str) -> dict:
    doc = parse_dxf(Path(path).read_text(errors="replace"))
    ents = [e for e in doc["entities"] if not layer or e["layer"] == layer]
    by_type: dict[str, int] = {}
    by_layer: dict[str, int] = {}
    boxes = [b for b in (_entity_bbox(e) for e in ents) if b]
    for e in ents:
        by_type[e["type"]] = by_type.get(e["type"], 0) + 1
        by_layer[e["layer"]] = by_layer.get(e["layer"], 0) + 1
    ext = None
    if boxes:
        ext = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
    texts = [e["text"] for e in ents if e["type"] in ("TEXT", "MTEXT") and e["text"]][:40]
    dims = [e["measurement"] for e in ents if e["type"] == "DIMENSION"][:40]
    tr = [f"units: {UNIT_NAMES.get(doc['insunits'], doc['insunits'])}", f"entities by type: {by_type}", f"entities by layer: {by_layer}"]
    if ext:
        tr.append(f"extents: x [{g6(ext[0])}, {g6(ext[2])}] y [{g6(ext[1])}, {g6(ext[3])}] (width {g6(ext[2] - ext[0])}, height {g6(ext[3] - ext[1])})")
    if texts:
        tr.append(f"text: {texts}")
    if dims:
        tr.append(f"dimension values: {dims}")
    return R(len(ents), "entities", tr, extents=ext, by_type=by_type, by_layer=by_layer, insunits=doc["insunits"], dimension_values=dims, texts=texts)


@calc("dxf_measure", D, "Measure DXF entities",
      "Lengths of lines, polylines, arcs; diameters of circles; areas of closed polylines, on a layer, with optional match against expected values.",
      "line length = |end - start|; circle d = 2r; closed polyline area by the shoelace formula",
      [I("path", "file", "-", "path of the .dxf file"), I("layer", "str", "-", "layer to measure ('' for all)", ""),
       I("expect", "list", "[[kind, value, tol], ...]", "optional: kind is line|circle_d|polyline_area; checks that an entity with that measure exists within tol", [])],
      "mixed", "DXF reference", "verify drawn geometry against stated dimensions, to the millimetre", "units are the drawing's own: check dxf_summary for INSUNITS before comparing to a spec", ("dxf", "measure", "length", "diameter", "area", "drawing", "dimension"))
def dxf_measure(path: str, layer: str, expect: list) -> dict:
    ents = [e for e in parse_dxf(Path(path).read_text(errors="replace"))["entities"] if not layer or e["layer"] == layer]
    lines = sorted(_entity_len(e) for e in ents if e["type"] == "LINE")
    circles = sorted(2 * e["radius"] for e in ents if e["type"] == "CIRCLE")
    areas = []
    for e in ents:
        if e["type"] in ("LWPOLYLINE", "POLYLINE") and e["closed"] and len(e["points"]) >= 3:
            p = e["points"]
            areas.append(abs(sum(p[k][0] * p[(k + 1) % len(p)][1] - p[(k + 1) % len(p)][0] * p[k][1] for k in range(len(p)))) / 2)
    areas.sort()
    pools = {"line": lines, "circle_d": circles, "polyline_area": areas}
    bad, tr = [], [f"{len(lines)} lines, {len(circles)} circles, {len(areas)} closed polylines"]
    for ex in expect:
        need(len(ex) == 3 and ex[0] in pools, "each expectation is [line|circle_d|polyline_area, value, tol]")
        kind, val, tol = ex[0], float(ex[1]), float(ex[2])
        near = min(pools[kind], key=lambda x: abs(x - val), default=None)
        if near is None:
            bad.append(f"no {kind} entities to match {g6(val)}")
        elif abs(near - val) > max(tol, 1e-9):
            bad.append(f"{kind}: closest to {g6(val)} is {g6(near)} (off by {near - val:+.6g}, tol {g6(tol)})")
        else:
            tr.append(f"{kind} {g6(val)} found as {g6(near)}")
    return R(len(ents), "entities", tr, bad, passed=not bad, line_lengths=lines[:50], circle_diameters=circles[:50], areas=areas[:50])


def read_stl(path: Path) -> list[tuple]:
    data = Path(path).read_bytes()
    if len(data) >= 84:
        n = struct.unpack("<I", data[80:84])[0]
        if 84 + 50 * n == len(data):
            tris = []
            for k in range(n):
                off = 84 + 50 * k + 12
                v = struct.unpack("<9f", data[off:off + 36])
                tris.append((v[0:3], v[3:6], v[6:9]))
            return tris
    pts = [tuple(float(x) for x in m) for m in re.findall(r"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data.decode("utf-8", "ignore"))]
    return [(pts[k], pts[k + 1], pts[k + 2]) for k in range(0, len(pts) - 2, 3)]


def mesh_stats(tris: list[tuple]) -> dict:
    need(tris, "mesh has no triangles")
    vol, edges = 0.0, {}
    xs = ys = zs = None
    mn = [float("inf")] * 3
    mx = [float("-inf")] * 3
    area = 0.0
    key = lambda p: tuple(round(c, 5) for c in p)
    for a, b, c in tris:
        vol += (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
        u, v = _sub(b, a), _sub(c, a)
        cr = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        area += _norm(cr) / 2
        for p in (a, b, c):
            for k in range(3):
                mn[k], mx[k] = min(mn[k], p[k]), max(mx[k], p[k])
        for p, q in ((a, b), (b, c), (c, a)):
            e = tuple(sorted((key(p), key(q))))
            edges[e] = edges.get(e, 0) + 1
    return {"triangles": len(tris), "volume_signed": vol, "volume": abs(vol), "area": area, "min": mn, "max": mx,
            "size": [mx[k] - mn[k] for k in range(3)], "watertight": all(n == 2 for n in edges.values()),
            "inside_out": vol < 0}


@calc("stl_summary", D, "Summarise an STL mesh",
      "Triangle count, bounding box, size, volume, surface area, watertightness and orientation of an STL file.",
      "signed volume by the divergence theorem; edge-count test for watertightness",
      [I("path", "file", "-", "path of the .stl file"), I("expect_size", "list", "[x, y, z]", "optional expected bounding-box size (sorted comparison), [] to skip", []),
       I("tol", "num", "same", "tolerance for the size comparison", 0.0)],
      "volume units", "mesh geometry", "check an exported part against its stated size and that it is a closed solid", "STL has no units: confirm the unit the task expects (mm vs m)", ("stl", "mesh", "volume", "bounding box", "watertight", "solid", "cad"))
def stl_summary(path: str, expect_size: list, tol: float) -> dict:
    s = mesh_stats(read_stl(Path(path)))
    warn = []
    if not s["watertight"]:
        warn.append("mesh is not watertight (open edges or non-manifold)")
    if s["inside_out"]:
        warn.append("normals point inward (negative volume)")
    tr = [f"{s['triangles']} triangles; size {[round(x, 6) for x in s['size']]}; volume {g6(s['volume'])}; area {g6(s['area'])}"]
    if expect_size:
        need(len(expect_size) == 3, "expect_size needs 3 numbers")
        got, want = sorted(s["size"]), sorted(float(x) for x in expect_size)
        for g, w in zip(got, want):
            if abs(g - w) > max(tol, 1e-9):
                warn.append(f"size {g6(g)} differs from expected {g6(w)} by {g - w:+.6g}")
    return R(s["volume"], "volume units", tr, warn, passed=not warn, size=s["size"], watertight=s["watertight"], area=s["area"], min=s["min"], max=s["max"])


@calc("mesh_clash_aabb", D, "Clearance between two STL parts by bounding box",
      "Bounding-box gap between two STL meshes (conservative: a positive gap proves no clash).",
      "same as clearance_check on the two meshes' bounding boxes",
      [I("path_a", "file", "-", "first .stl"), I("path_b", "file", "-", "second .stl"), I("required", "num", "same", "required clearance", 0.0)],
      "same as meshes", "geometry", "screening parts and equipment for clashes", "boxes overlapping does NOT prove the parts touch: use the result as a screen, then examine closer", ("clash", "stl", "mesh", "clearance", "assembly", "cad"))
def mesh_clash_aabb(path_a: str, path_b: str, required: float) -> dict:
    a, b = mesh_stats(read_stl(Path(path_a))), mesh_stats(read_stl(Path(path_b)))
    return _aabb_gap(a, b, required)


def _aabb_gap(a: dict, b: dict, required: float) -> dict:
    gaps = [max(b["min"][k] - a["max"][k], a["min"][k] - b["max"][k]) for k in range(3)]
    if all(g < 0 for g in gaps):
        return R(max(gaps), "same", ["bounding boxes overlap: parts may clash"], ["bounding boxes overlap"], passed=False, overlap=True)
    d = math.sqrt(sum(max(g, 0.0) ** 2 for g in gaps))
    ok = d >= required
    return R(d, "same", [f"bounding-box gap {g6(d)}"], [] if ok else [f"gap {g6(d)} below required {g6(required)}"], passed=ok, overlap=False)


# ------------------------------------------------------------------------------------- design principles
@calc("hole_edge_spacing", D, "Bolt-hole spacing and edge distance",
      "Checks hole centre spacing and edge distance against minimums stated as multiples of the bolt diameter or as absolute values.",
      "s >= s_min, e >= e_min; defaults 3 d spacing and 1.5 d edge if no explicit values are given",
      [I("d", "num", "same", "bolt diameter"), I("spacing", "num", "same", "actual centre-to-centre spacing"), I("edge", "num", "same", "actual edge distance to hole centre"),
       I("min_spacing", "num", "same", "required minimum spacing (0 = 3 d)", 0.0), I("min_edge", "num", "same", "required minimum edge distance (0 = 1.5 d)", 0.0)],
      "same as inputs", "AISC 360 J3.3 and J3.4 style rules (check the task's table for the actual minimum edge by size and edge type)", "connection plates, brackets, equipment feet", "the real minimum edge distance depends on bolt size and edge type: pass it explicitly from the task's table", ("bolt", "hole", "edge distance", "spacing", "connection", "plate", "cad"))
def hole_edge_spacing(d: float, spacing: float, edge: float, min_spacing: float, min_edge: float) -> dict:
    positive(d=d, spacing=spacing, edge=edge)
    ms, me = (min_spacing or 3.0 * d), (min_edge or 1.5 * d)
    warn = []
    if spacing < ms:
        warn.append(f"spacing {g6(spacing)} < minimum {g6(ms)} (short by {g6(ms - spacing)})")
    if edge < me:
        warn.append(f"edge distance {g6(edge)} < minimum {g6(me)} (short by {g6(me - edge)})")
    return R(min(spacing - ms, edge - me), "same", [f"spacing {g6(spacing)} vs {g6(ms)}; edge {g6(edge)} vs {g6(me)}"], warn, passed=not warn)


@calc("slope_geometry", D, "Convert between slope, angle and rise/run",
      "Slope as ratio, percent, degrees and run per unit rise.",
      "angle = atan(rise/run); percent = 100 rise/run",
      [I("rise", "num", "same", "vertical change"), I("run", "num", "same", "horizontal distance")],
      "degrees", "geometry", "ADA ramps, roof pitch, grading, pipe fall", "give run and rise in the same unit", ("slope", "ramp", "pitch", "grade", "angle", "ada"))
def slope_geometry(rise: float, run: float) -> dict:
    positive(run=run)
    s = rise / run
    return R(math.degrees(math.atan(s)), "degrees", [f"ratio {g6(s)} = {g6(100 * s)} percent = 1:{g6(1 / s) if s else 'inf'}"], ratio=s, percent=100 * s)


@calc("travel_path_length", D, "Length of a polyline path",
      "Total length of a route from its vertices (egress paths, cable and pipe runs).",
      "sum of segment lengths",
      [I("points", "list", "[[x, y, (z)], ...]", "route vertices in order")],
      "same as inputs", "geometry", "travel distance, cable length, pipe length", "route must follow the walkable or routable path, not the straight line", ("length", "route", "egress", "travel distance", "cable length", "pipe length"))
def travel_path_length(points: list) -> dict:
    p = [_pt(x) for x in points]
    need(len(p) >= 2, "need at least 2 points")
    segs = [_norm(_sub(b, a)) for a, b in zip(p, p[1:])]
    return R(sum(segs), "same", [f"{len(segs)} segments, total {g6(sum(segs))}"], segments=segs)
