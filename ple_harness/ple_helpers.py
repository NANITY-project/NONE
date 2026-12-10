"""Helpers the harness copies into the task container as /tmp/ple_helpers.py, for the model to import.

    import sys; sys.path.insert(0, "/tmp"); import ple_helpers as h

Two kinds, both task-agnostic and formula-free:
  BUILDERS  write_xlsx, write_dxf, write_pdf, pack_zip      files that cannot be written with the wrong API call
  READERS   ifc_summary, ply_summary, dxf_summary           measure the real input files instead of guessing from text
            compare_extents                                 the same footprint seen by several sources, flagged when they disagree

Needs only the standard library, plus openpyxl / ezdxf / reportlab / numpy for the functions that name them (the
task text says which are installed). Every function raises ValueError with a plain message when its input is wrong.
"""
from __future__ import annotations

import math
import re
import struct
import zipfile
from collections import Counter
from pathlib import Path


# ====================================================================================================== builders
def _sheet_columns_rows(name: str, spec) -> tuple[list, list]:
    """A sheet is either {"columns": [...], "rows": [[...], ...]} or a plain list of rows whose first row is the header."""
    if isinstance(spec, dict):
        return list(spec.get("columns") or []), list(spec.get("rows") or [])
    if isinstance(spec, (list, tuple)):
        if not spec:
            raise ValueError(f"write_xlsx: sheet {name!r} is an empty list; give a header row and the data rows")
        return list(spec[0]), [list(r) for r in spec[1:]]
    raise ValueError(f"write_xlsx: sheet {name!r} must be a list of rows or a dict with 'columns' and 'rows', got {type(spec).__name__}")


def write_xlsx(path: str, sheets: dict) -> str:
    """sheets = {"Sheet name": {"columns": ["A", "B"], "rows": [[1, 2], ...]}} or {"Sheet name": [["A", "B"], [1, 2], ...]}
    (a plain list of rows, the first row being the header). Sheet names and column headers are written exactly as given
    (a task that names a worksheet or a header means it literally); the file is reopened to confirm."""
    import openpyxl
    if not sheets:
        raise ValueError("write_xlsx: no sheets")
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    headers: dict = {}
    for name, spec in sheets.items():
        if len(name) > 31 or re.search(r"[\[\]:*?/\\]", name):
            raise ValueError(f"write_xlsx: {name!r} is not a valid sheet name (31 characters, none of []:*?/\\)")
        cols, rows = _sheet_columns_rows(name, spec)
        if not cols:
            raise ValueError(f"write_xlsx: sheet {name!r} has no columns")
        ws = wb.create_sheet(name)
        ws.append(cols)
        for r in rows:
            if len(r) != len(cols):
                raise ValueError(f"write_xlsx: a row of sheet {name!r} has {len(r)} cells for {len(cols)} columns: {list(r)[:4]}")
            ws.append(list(r))
        headers[name] = cols
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    back = openpyxl.load_workbook(path)
    for name, cols in headers.items():
        got = [c.value for c in back[name][1]]
        if got != cols:
            raise ValueError(f"write_xlsx: sheet {name!r} headers did not survive: {got}")
    return path


def write_dxf(path: str, layers: dict, entities: list, units: str = "ft") -> str:
    """layers = {"NAME": aci_colour}; entities = dicts, each with "layer" and a "type":
         line      start, end                 polyline  points, closed (default False)
         circle    center, radius             text      text, pos, height (default 2.5)
    Entities on a layer that is not declared are refused. units: ft, in, mm, cm, m. The file is reopened and counted."""
    import ezdxf
    from ezdxf import units as U
    unit_code = {"ft": U.FT, "in": U.IN, "mm": U.MM, "cm": U.CM, "m": U.M}.get(units)
    if unit_code is None:
        raise ValueError(f"write_dxf: units must be one of ft, in, mm, cm, m (got {units!r})")
    doc = ezdxf.new("R2010", setup=True)
    doc.units = unit_code
    for name, colour in layers.items():
        if name not in doc.layers:
            doc.layers.add(name, color=int(colour))
    msp = doc.modelspace()
    for e in entities:
        layer, kind = e.get("layer"), e.get("type")
        if layer not in layers:
            raise ValueError(f"write_dxf: entity {e} is on layer {layer!r}, which is not in layers {sorted(layers)}")
        attr = {"layer": layer}
        if kind == "line":
            msp.add_line(tuple(e["start"]), tuple(e["end"]), dxfattribs=attr)
        elif kind == "polyline":
            msp.add_lwpolyline([tuple(p)[:2] for p in e["points"]], close=bool(e.get("closed")), dxfattribs=attr)
        elif kind == "circle":
            msp.add_circle(tuple(e["center"]), float(e["radius"]), dxfattribs=attr)
        elif kind == "text":
            t = msp.add_text(str(e["text"]), height=float(e.get("height", 2.5)), dxfattribs=attr)
            t.set_placement(tuple(e["pos"])[:2])
        else:
            raise ValueError(f"write_dxf: unknown entity type {kind!r} (line, polyline, circle, text)")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(path)
    n = len(ezdxf.readfile(path).modelspace())
    if n != len(entities):
        raise ValueError(f"write_dxf: wrote {len(entities)} entities but the reopened file holds {n}")
    return path


def write_pdf(path: str, title: str, sections: list) -> str:
    """sections = [("Heading", [item, ...]), ...]; an item is a paragraph (str) or a table: {"table": [[header...], [row...]]}.
    Real content only: an empty section is refused (a heading with nothing under it reads as a stub)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    st = getSampleStyleSheet()
    flow = [Paragraph(title, st["Title"]), Spacer(1, 10)]
    for heading, items in sections:
        if not items:
            raise ValueError(f"write_pdf: section {heading!r} is empty")
        flow.append(Paragraph(heading, st["Heading2"]))
        for it in items:
            if isinstance(it, dict) and "table" in it:
                t = Table([[str(c) for c in row] for row in it["table"]], repeatRows=1)
                t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke),
                                       ("FONTSIZE", (0, 0), (-1, -1), 8)]))
                flow += [t, Spacer(1, 8)]
            else:
                flow += [Paragraph(str(it).replace("&", "&amp;").replace("<", "&lt;"), st["BodyText"]), Spacer(1, 4)]
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    SimpleDocTemplate(path, pagesize=letter, title=title).build(flow)
    return path


def pack_zip(path: str, files: list, exact: list | None = None) -> str:
    """Zip `files` flat (base names at the archive root). With `exact` (the names the task requires), the archive must hold
    exactly those names: a missing or extra file is an error, and nothing is written."""
    names = [Path(f).name for f in files]
    if len(set(names)) != len(names):
        raise ValueError(f"pack_zip: two files share a base name: {names}")
    for f in files:
        if not Path(f).is_file():
            raise ValueError(f"pack_zip: {f} does not exist")
    if exact is not None and sorted(names) != sorted(exact):
        raise ValueError(f"pack_zip: archive would hold {sorted(names)} but the task requires exactly {sorted(exact)}; "
                         f"missing {sorted(set(exact) - set(names))}, extra {sorted(set(names) - set(exact))}")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for f, n in zip(files, names):
            z.write(f, n)
    with zipfile.ZipFile(path) as z:
        if sorted(z.namelist()) != sorted(names):
            raise ValueError("pack_zip: the reopened archive does not match the file list")
    return path


# ====================================================================================================== readers
def _step_entities(text: str) -> dict[int, tuple[str, str]]:
    """#id -> (TYPE, argument text) for every entity of a STEP (IFC) file. Text only, no IFC library."""
    out = {}
    for m in re.finditer(r"#(\d+)\s*=\s*([A-Za-z0-9_]+)\s*\((.*?)\)\s*;", text, re.S):
        out[int(m.group(1))] = (m.group(2).upper(), m.group(3))
    return out


def _split_args(s: str) -> list[str]:
    """Top-level arguments of a STEP argument string (commas inside parentheses and quotes do not split)."""
    args, depth, cur, quote = [], 0, [], False
    for ch in s:
        if ch == "'":
            quote = not quote
        if not quote and ch == "(":
            depth += 1
        elif not quote and ch == ")":
            depth -= 1
        if ch == "," and depth == 0 and not quote:
            args.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    args.append("".join(cur).strip())
    return args


def _refs(s: str) -> list[int]:
    return [int(x) for x in re.findall(r"#(\d+)", s)]


def _nums(s: str) -> list[float]:
    return [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s)]


def _norm(v):
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / n for c in v)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _matmul(a, b):
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)) for i in range(4))


IDENT = tuple(tuple(1.0 if i == j else 0.0 for j in range(4)) for i in range(4))


def ifc_summary(path: str, max_list: int = 200) -> dict:
    """What an IFC (STEP text) file holds, without ifcopenshell.

    Returns counts by entity type, building storeys with elevations, every wall with its axis end points in WORLD
    coordinates (the wall's placement chain resolved: translation and rotation) and its length, door / window / opening
    names, the length unit, and the extents of the wall axes.

    Limits, stated plainly: positions come from placements and 'Axis' polylines only. A wall with no Axis representation has
    an origin but no length. Extents are of the wall axes (centre lines), not of the outer faces, and the scale is the file's
    own length unit (`length_unit`). Raw IfcCartesianPoint values are NOT world positions: do not take a footprint from them."""
    ent = _step_entities(Path(path).read_text(errors="replace"))
    if not ent:
        raise ValueError(f"ifc_summary: no STEP entities found in {path}")
    counts = Counter(t for t, _ in ent.values())

    def point(i):
        t, a = ent.get(i, ("", ""))
        return tuple((_nums(a) + [0.0, 0.0, 0.0])[:3]) if t == "IFCCARTESIANPOINT" else (0.0, 0.0, 0.0)

    def direction(i):
        t, a = ent.get(i, ("", ""))
        v = tuple((_nums(a) + [0.0, 0.0, 0.0])[:3]) if t == "IFCDIRECTION" else None
        return _norm(v) if v and any(v) else None

    cache: dict[int, tuple] = {}

    def world(pl_id):
        """4x4 matrix of an IfcLocalPlacement (row-major, column vectors), parents first."""
        if pl_id in cache:
            return cache[pl_id]
        t, a = ent.get(pl_id, ("", ""))
        if t != "IFCLOCALPLACEMENT":
            return IDENT
        parent_s, rel_s = _split_args(a)[:2]
        parent = world(_refs(parent_s)[0]) if _refs(parent_s) else IDENT
        local = IDENT
        rt, ra = ent.get(_refs(rel_s)[0], ("", "")) if _refs(rel_s) else ("", "")
        if rt == "IFCAXIS2PLACEMENT3D":
            parts = _split_args(ra)
            loc = point(_refs(parts[0])[0]) if _refs(parts[0]) else (0.0, 0.0, 0.0)
            z = direction(_refs(parts[1])[0]) if len(parts) > 1 and _refs(parts[1]) else None
            x = direction(_refs(parts[2])[0]) if len(parts) > 2 and _refs(parts[2]) else None
            z = z or (0.0, 0.0, 1.0)
            if x is None or abs(sum(p * q for p, q in zip(x, z))) > 0.999:
                x = (1.0, 0.0, 0.0) if abs(z[0]) < 0.9 else (0.0, 1.0, 0.0)
            x = _norm(tuple(xc - zc * sum(p * q for p, q in zip(x, z)) for xc, zc in zip(x, z)))
            y = _cross(z, x)
            local = ((x[0], y[0], z[0], loc[0]), (x[1], y[1], z[1], loc[1]), (x[2], y[2], z[2], loc[2]), (0.0, 0.0, 0.0, 1.0))
        elif rt == "IFCAXIS2PLACEMENT2D":
            parts = _split_args(ra)
            loc = point(_refs(parts[0])[0]) if _refs(parts[0]) else (0.0, 0.0, 0.0)
            x = direction(_refs(parts[1])[0]) if len(parts) > 1 and _refs(parts[1]) else (1.0, 0.0, 0.0)
            local = ((x[0], -x[1], 0.0, loc[0]), (x[1], x[0], 0.0, loc[1]), (0.0, 0.0, 1.0, 0.0), (0.0, 0.0, 0.0, 1.0))
        cache[pl_id] = _matmul(parent, local)
        return cache[pl_id]

    def apply(m, p):
        return tuple(m[i][0] * p[0] + m[i][1] * p[1] + m[i][2] * p[2] + m[i][3] for i in range(3))

    def axis_points(rep_id):
        """Local end points of the 'Axis' polyline of a product definition shape, or None."""
        t, a = ent.get(rep_id, ("", ""))
        if t != "IFCPRODUCTDEFINITIONSHAPE":
            return None
        for r in _refs(_split_args(a)[2] if len(_split_args(a)) > 2 else ""):
            rt, ra = ent.get(r, ("", ""))
            if rt == "IFCSHAPEREPRESENTATION" and "'AXIS'" in ra.upper():
                for it in _refs(_split_args(ra)[3] if len(_split_args(ra)) > 3 else ""):
                    pt, pa = ent.get(it, ("", ""))
                    if pt == "IFCPOLYLINE":
                        return [point(i) for i in _refs(pa)]
        return None

    walls, extents_pts = [], []
    for i, (t, a) in sorted(ent.items()):
        if t not in ("IFCWALL", "IFCWALLSTANDARDCASE"):
            continue
        args = _split_args(a)
        name = args[2].strip("'") if len(args) > 2 else ""
        pl = _refs(args[5])[0] if len(args) > 5 and _refs(args[5]) else None
        m = world(pl) if pl else IDENT
        rec = {"id": i, "name": name, "origin": tuple(round(v, 4) for v in apply(m, (0.0, 0.0, 0.0)))}
        loc = axis_points(_refs(args[6])[0]) if len(args) > 6 and _refs(args[6]) else None
        if loc and len(loc) >= 2:
            pts = [apply(m, p) for p in loc]
            rec["axis"] = [tuple(round(v, 4) for v in p) for p in pts]
            rec["length"] = round(sum(math.dist(pts[k][:2], pts[k + 1][:2]) for k in range(len(pts) - 1)), 4)
            extents_pts += [p[:2] for p in pts]
        walls.append(rec)

    storeys = []
    for i, (t, a) in sorted(ent.items()):
        if t == "IFCBUILDINGSTOREY":
            args = _split_args(a)
            elev = _nums(args[9]) if len(args) > 9 else []
            storeys.append({"id": i, "name": args[2].strip("'") if len(args) > 2 else "", "elevation": elev[0] if elev else None})

    def named(types):
        out = []
        for i, (t, a) in sorted(ent.items()):
            if t in types:
                args = _split_args(a)
                out.append({"id": i, "name": args[2].strip("'") if len(args) > 2 else ""})
        return out

    unit = "unknown"
    for t, a in ent.values():
        if t == "IFCSIUNIT" and "LENGTHUNIT" in a.upper():
            prefix = re.search(r"\.(MILLI|CENTI|KILO)\.", a.upper())
            unit = {"MILLI": "millimetre", "CENTI": "centimetre", "KILO": "kilometre"}.get(prefix.group(1) if prefix else "", "metre")
        elif t == "IFCCONVERSIONBASEDUNIT" and re.search(r"FOOT|FEET", a.upper()):
            unit = "foot"
    ext = None
    if extents_pts:
        xs, ys = [p[0] for p in extents_pts], [p[1] for p in extents_pts]
        ext = {"xmin": min(xs), "xmax": max(xs), "ymin": min(ys), "ymax": max(ys), "width": max(xs) - min(xs), "depth": max(ys) - min(ys),
               "basis": "wall axes (centre lines), world coordinates"}
    return {"length_unit": unit, "entity_counts": dict(counts.most_common(40)), "wall_count": len(walls),
            "walls": walls[:max_list], "walls_without_axis": sum(1 for w in walls if "axis" not in w), "storeys": storeys,
            "doors": named({"IFCDOOR"})[:max_list], "windows": named({"IFCWINDOW"})[:max_list],
            "openings": named({"IFCOPENINGELEMENT"})[:max_list], "extents": ext}


_PLY_TYPES = {"char": "i1", "int8": "i1", "uchar": "u1", "uint8": "u1", "short": "i2", "int16": "i2", "ushort": "u2",
              "uint16": "u2", "int": "i4", "int32": "i4", "uint": "u4", "uint32": "u4", "float": "f4", "float32": "f4",
              "double": "f8", "float64": "f8"}


def ply_summary(path: str) -> dict:
    """Extents of a PLY point cloud (ascii or binary), read with numpy. Gives the full min/max and robust 0.5 / 99.5 percentile
    bounds (a few stray points should not set a building's size), the point count and a coarse height histogram (the levels of
    flat tops show as peaks). Units are the file's own: PLY carries none, so say which you assumed."""
    import numpy as np
    raw = Path(path).read_bytes()
    end = raw.find(b"end_header")
    if end < 0 or not raw.startswith(b"ply"):
        raise ValueError(f"ply_summary: {path} is not a PLY file")
    body_at = raw.index(b"\n", end) + 1
    header = raw[:body_at].decode("ascii", "replace").splitlines()
    fmt, n, props, in_vertex = "", 0, [], False
    for line in header:
        w = line.split()
        if w[:1] == ["format"]:
            fmt = w[1]
        elif w[:2] == ["element", "vertex"]:
            n, in_vertex = int(w[2]), True
        elif w[:1] == ["element"]:
            in_vertex = False
        elif w[:1] == ["property"] and in_vertex:
            if w[1] == "list":
                raise ValueError("ply_summary: list properties on vertices are not supported")
            props.append((w[2], _PLY_TYPES[w[1]]))
    names = [p[0] for p in props]
    if not {"x", "y", "z"} <= set(names):
        raise ValueError(f"ply_summary: vertex properties are {names}; x, y and z are needed")
    if fmt == "ascii":
        rows = np.loadtxt(path, skiprows=len(header), max_rows=n, usecols=[names.index(c) for c in "xyz"], ndmin=2)
        pts = rows.astype(float)
    else:
        order = "<" if fmt == "binary_little_endian" else ">"
        dt = np.dtype([(nm, order + t) for nm, t in props])
        arr = np.frombuffer(raw, dtype=dt, count=n, offset=body_at)
        pts = np.stack([arr[c].astype(float) for c in "xyz"], axis=1)
    if len(pts) == 0:
        raise ValueError("ply_summary: no points")
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    rlo, rhi = np.percentile(pts, 0.5, axis=0), np.percentile(pts, 99.5, axis=0)
    hist, edges = np.histogram(pts[:, 2], bins=20)
    return {"points": int(len(pts)), "min": [float(v) for v in lo], "max": [float(v) for v in hi],
            "robust_min": [float(v) for v in rlo], "robust_max": [float(v) for v in rhi],
            "extents_xy": {"xmin": float(lo[0]), "xmax": float(hi[0]), "ymin": float(lo[1]), "ymax": float(hi[1]),
                           "width": float(hi[0] - lo[0]), "depth": float(hi[1] - lo[1])},
            "robust_extents_xy": {"xmin": float(rlo[0]), "xmax": float(rhi[0]), "ymin": float(rlo[1]), "ymax": float(rhi[1]),
                                  "width": float(rhi[0] - rlo[0]), "depth": float(rhi[1] - rlo[1])},
            "z_histogram": [{"z_from": float(edges[i]), "z_to": float(edges[i + 1]), "points": int(hist[i])} for i in range(len(hist))]}


def dxf_summary(path: str) -> dict:
    """Units, layers (entity counts and extents per layer), overall extents and text strings of a DXF file, via ezdxf."""
    import ezdxf
    from ezdxf import bbox
    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    per: dict[str, list] = {}
    texts = []
    for e in msp:
        per.setdefault(e.dxf.layer, []).append(e)
        if e.dxftype() in ("TEXT", "MTEXT"):
            texts.append(e.dxf.text if e.dxftype() == "TEXT" else e.text)

    def box(entities):
        b = bbox.extents(entities)
        if not b.has_data:
            return None
        lo, hi = b.extmin, b.extmax
        return {"xmin": lo.x, "xmax": hi.x, "ymin": lo.y, "ymax": hi.y, "width": hi.x - lo.x, "depth": hi.y - lo.y}

    return {"units_code": doc.units, "entities": len(msp), "layers": {n: {"entities": len(v), "types": dict(Counter(x.dxftype() for x in v)),
            "extents": box(v)} for n, v in sorted(per.items())}, "extents": box(list(msp)), "texts": texts[:60]}


def compare_extents(tolerance: float = 0.02, **sources) -> dict:
    """compare_extents(ifc=ifc_summary(...)["extents"], dxf=dxf_summary(...)["extents"], scan=ply_summary(...)["robust_extents_xy"]).
    Each source needs 'width' and 'depth' in ONE common unit (convert first). Returns each source's size and the relative gap
    to the first source; `agree` is False when any gap exceeds `tolerance`, which is the cue to find out which file is
    out of date or in other units before using either number."""
    rows = {k: (float(v["width"]), float(v["depth"])) for k, v in sources.items() if v}
    if len(rows) < 2:
        raise ValueError("compare_extents: give at least two sources that have extents")
    (ref_name, (rw, rd)) = next(iter(rows.items()))
    out, agree = {}, True
    for k, (w, d) in rows.items():
        gw, gd = abs(w - rw) / max(abs(rw), 1e-12), abs(d - rd) / max(abs(rd), 1e-12)
        out[k] = {"width": w, "depth": d, "gap_width": round(gw, 4), "gap_depth": round(gd, 4)}
        agree = agree and gw <= tolerance and gd <= tolerance
    return {"reference": ref_name, "sources": out, "agree": agree, "tolerance": tolerance}
