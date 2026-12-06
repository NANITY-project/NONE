"""Deterministic file linters. Each returns a CheckResult (name is filled by the Registry).

Add linters only for deliverable types the dev tasks actually use.
"""
from __future__ import annotations

import json
import re
import struct
import subprocess
import sys
from pathlib import Path

from .checks import CheckContext, CheckResult


# ---------------------------------------------------------------- STL / mesh
def _read_stl(path: Path) -> list[tuple]:
    data = path.read_bytes()
    tris: list[tuple] = []
    if len(data) >= 84:
        n = struct.unpack("<I", data[80:84])[0]
        if 84 + 50 * n == len(data):  # binary
            for i in range(n):
                off = 84 + 50 * i + 12
                v = struct.unpack("<9f", data[off:off + 36])
                tris.append((v[0:3], v[3:6], v[6:9]))
            return tris
    verts = re.findall(
        r"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data.decode("utf-8", "ignore")
    )
    pts = [tuple(float(x) for x in v) for v in verts]
    for i in range(0, len(pts) - 2, 3):
        tris.append((pts[i], pts[i + 1], pts[i + 2]))
    return tris


def stl_stats(path: Path) -> dict:
    tris = _read_stl(path)
    if not tris:
        return {"triangles": 0}
    vol = 0.0
    xs, ys, zs = [], [], []
    edges: dict[tuple, int] = {}
    key = lambda p: tuple(round(c, 6) for c in p)
    for a, b, c in tris:
        vol += (
            a[0] * (b[1] * c[2] - b[2] * c[1])
            - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0])
        ) / 6.0
        for p in (a, b, c):
            xs.append(p[0]); ys.append(p[1]); zs.append(p[2])
        for p, q in ((a, b), (b, c), (c, a)):
            e = tuple(sorted((key(p), key(q))))
            edges[e] = edges.get(e, 0) + 1
    return {
        "triangles": len(tris),
        "volume": abs(vol),
        "bbox": (max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)),
        "watertight": all(c == 2 for c in edges.values()),
    }


def check_stl(ctx: CheckContext, rel: str, volume_param: str | None = None,
              bbox_params: tuple[str, str, str] | None = None,
              rel_tol: float = 0.02) -> CheckResult:
    p = ctx.path(rel)
    if not p.exists():
        return CheckResult(passed=False, detail=f"{rel} missing")
    s = stl_stats(p)
    if s["triangles"] == 0:
        return CheckResult(passed=False, detail=f"{rel} has no triangles")
    if s["volume"] <= 0:
        return CheckResult(passed=False, detail=f"{rel} has zero volume")
    problems = []
    if not s["watertight"]:
        problems.append("mesh is not watertight")
    margin = None
    if volume_param:
        want = float(ctx.params.get(volume_param))
        err = abs(s["volume"] - want) / max(abs(want), 1e-12)
        margin = (rel_tol - err) / rel_tol
        if err > rel_tol:
            problems.append(f"volume {s['volume']:.6g} vs param {want:.6g} (err {err:.1%})")
    if bbox_params:
        for got, pn in zip(sorted(s["bbox"]), sorted(float(ctx.params.get(n)) for n in bbox_params)):
            if abs(got - pn) / max(abs(pn), 1e-12) > rel_tol:
                problems.append(f"bbox dimension {got:.6g} vs param {pn:.6g}")
    return CheckResult(passed=not problems, margin=margin, detail="; ".join(problems) or "ok")


# ------------------------------------------------- output numbers vs params
def check_json_matches_params(ctx: CheckContext, rel: str, mapping: dict[str, str],
                              rel_tol: float = 1e-6) -> CheckResult:
    """mapping: dotted path inside the JSON file -> param name."""
    p = ctx.path(rel)
    if not p.exists():
        return CheckResult(passed=False, detail=f"{rel} missing")
    doc = json.loads(p.read_text())
    bad = []
    for jpath, pname in mapping.items():
        node = doc
        try:
            for part in jpath.split("."):
                node = node[part]
        except (KeyError, TypeError):
            bad.append(f"{jpath} missing in {rel}")
            continue
        want = ctx.params.get(pname)
        if abs(float(node) - float(want)) > rel_tol * max(abs(float(want)), 1e-12):
            bad.append(f"{jpath}={node} but param {pname}={want}")
    return CheckResult(passed=not bad, detail="; ".join(bad) or "ok")


# ------------------------------------------------------------ spreadsheets
def check_xlsx(ctx: CheckContext, rel: str, formula_ranges: list[tuple[str, str]] | None = None) -> CheckResult:
    try:
        import openpyxl
    except ImportError:
        return CheckResult(verified=False, detail="openpyxl not installed")
    p = ctx.path(rel)
    if not p.exists():
        return CheckResult(passed=False, detail=f"{rel} missing")
    problems = []
    wb_v = openpyxl.load_workbook(p, data_only=True)
    for ws in wb_v.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("#"):
                    problems.append(f"{ws.title}!{c.coordinate} = {c.value}")
    wb_f = openpyxl.load_workbook(p)
    for sheet, rng in formula_ranges or []:
        for row in wb_f[sheet][rng]:
            for c in row:
                if not (isinstance(c.value, str) and c.value.startswith("=")):
                    problems.append(f"{sheet}!{c.coordinate} is hardcoded, formula required")
    return CheckResult(passed=not problems, detail="; ".join(problems[:10]) or "ok")


# ----------------------------------------------------------------- scripts
def check_script_runs(ctx: CheckContext, script_rel: str, expected_outputs: list[str],
                      timeout: int = 120) -> CheckResult:
    sp = ctx.path(script_rel)
    if not sp.exists():
        return CheckResult(passed=False, detail=f"{script_rel} missing")
    try:
        r = subprocess.run([sys.executable, str(sp)], cwd=ctx.workdir, capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return CheckResult(passed=False, detail=f"{script_rel} timed out after {timeout}s")
    if r.returncode != 0:
        return CheckResult(passed=False, detail=f"{script_rel} exit {r.returncode}: {r.stderr[-300:]}")
    missing = [o for o in expected_outputs if not ctx.path(o).exists()]
    return CheckResult(passed=not missing, detail=f"missing outputs: {missing}" if missing else "ok")
