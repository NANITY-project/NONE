"""Cross-discipline helpers: capacity margins, table lookups, interpolation, unit conversion, tolerance stacks."""
from __future__ import annotations

import math

from .core import I, R, calc, g6, need, positive

D = "general"


@calc("capacity_margin", D, "Capacity versus demand margin",
      "Margin = capacity/demand - 1 (the same definition the harness pain meter uses). >= 0 passes.",
      "margin = capacity / demand - 1; utilisation = demand / capacity",
      [I("demand", "num", "any", "demand, load or required value"),
       I("capacity", "num", "same as demand", "capacity, resistance or limit"),
       I("min_margin", "num", "-", "required margin, e.g. 0.1 for 10 percent", 0.0)],
      "-", "definition", "any pass/fail design check where capacity must exceed demand",
      "demand and capacity must be in the same unit and on the same basis (factored vs unfactored, LRFD vs ASD)",
      ("check", "ratio", "utilisation", "margin", "dcr"))
def capacity_margin(demand: float, capacity: float, min_margin: float) -> dict:
    positive(demand=demand)
    need(capacity >= 0, "capacity must be >= 0")
    m = capacity / demand - 1.0
    ok = m >= min_margin
    return R(m, "-", [f"margin = {g6(capacity)}/{g6(demand)} - 1 = {g6(m)}", f"utilisation = {g6(demand / capacity)}"],
             [] if ok else [f"margin {g6(m)} is below the required {g6(min_margin)}"],
             passed=ok, utilisation=demand / capacity)


@calc("select_from_table", D, "Smallest table entry that meets a requirement",
      "Pick the smallest entry whose value is >= (or <=) the requirement from a table you give it "
      "(conductor sizes, breaker ratings, pipe sizes, motor sizes, member sizes...).",
      "choose the entry with the least value such that value >= required (mode 'ge') or the largest with value <= required (mode 'le')",
      [I("rows", "list", "[[label, value], ...]", "table rows copied from the task's documents"),
       I("required", "num", "same as values", "requirement"),
       I("mode", "str", "ge|le", "'ge' = smallest value >= required; 'le' = largest value <= required", "ge")],
      "label", "definition", "standard sizes: round a calculated requirement up (or a limit down) to the table",
      "the table must come from the governing document and edition; this tool never supplies table values",
      ("table", "standard size", "round up", "conductor size", "breaker", "lookup"))
def select_from_table(rows: list, required: float, mode: str) -> dict:
    need(rows, "rows is empty")
    parsed = []
    for r in rows:
        need(isinstance(r, (list, tuple)) and len(r) == 2, "each row must be [label, value]")
        parsed.append((r[0], float(r[1])))
    parsed.sort(key=lambda p: p[1])
    if mode == "ge":
        ok = [p for p in parsed if p[1] >= required]
        need(ok, f"no table entry reaches {g6(required)}; the largest is {g6(parsed[-1][1])}")
        pick = ok[0]
    elif mode == "le":
        ok = [p for p in parsed if p[1] <= required]
        need(ok, f"no table entry is within {g6(required)}; the smallest is {g6(parsed[0][1])}")
        pick = ok[-1]
    else:
        raise ValueError("mode must be 'ge' or 'le'")
    return R(pick[0], "label", [f"required {g6(required)} -> {pick[0]} (value {g6(pick[1])})"], entry_value=pick[1])


@calc("interpolate", D, "Linear interpolation in a table",
      "Linear interpolation (optionally log-log) between table points, with an out-of-range warning.",
      "y = y0 + (x - x0) (y1 - y0) / (x1 - x0)",
      [I("points", "list", "[[x, y], ...]", "table points"), I("x", "num", "x units", "query"),
       I("log", "bool", "-", "interpolate in log-log space (positive values only)", False)],
      "y units", "definition", "table lookups between rows: wind exposure factors vs height, soil values vs depth, curves",
      "extrapolation is refused; many design codes forbid interpolation for some tables, check the document",
      ("table", "lookup", "interpolation", "curve"))
def interpolate(points: list, x: float, log: bool) -> dict:
    pts = sorted((float(p[0]), float(p[1])) for p in points)
    need(len(pts) >= 2, "need at least two points")
    need(pts[0][0] <= x <= pts[-1][0], f"x={g6(x)} is outside the table range [{g6(pts[0][0])}, {g6(pts[-1][0])}]")
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= x <= x1:
            if x1 == x0:
                return R(y0, "y units")
            if log:
                need(min(x0, x1, y0, y1, x) > 0, "log interpolation needs positive values")
                t = (math.log(x) - math.log(x0)) / (math.log(x1) - math.log(x0))
                y = math.exp(math.log(y0) + t * (math.log(y1) - math.log(y0)))
            else:
                y = y0 + (x - x0) * (y1 - y0) / (x1 - x0)
            return R(y, "y units", [f"between ({g6(x0)}, {g6(y0)}) and ({g6(x1)}, {g6(y1)}) -> {g6(y)}"])
    raise ValueError("x not bracketed")


@calc("percent_difference", D, "Relative difference between two values",
      "Relative difference of a computed value from a reference, for comparing hand calcs to model output.",
      "pct = (value - reference) / |reference| * 100",
      [I("value", "num", "any", "value under test"), I("reference", "num", "same", "reference value"),
       I("tol_pct", "num", "percent", "tolerance to report pass/fail against", 5.0)],
      "percent", "definition", "cross-checking two independent methods (hand calc vs simulation)", "",
      ("compare", "cross check", "verify", "difference", "error"))
def percent_difference(value: float, reference: float, tol_pct: float) -> dict:
    need(reference != 0, "reference is zero")
    p = (value - reference) / abs(reference) * 100.0
    return R(p, "percent", [f"({g6(value)} - {g6(reference)}) / {g6(abs(reference))} = {g6(p)} percent"],
             [] if abs(p) <= tol_pct else [f"differs by more than {g6(tol_pct)} percent"], within_tol=abs(p) <= tol_pct)


# ------------------------------------------------------------------------------------- unit conversion
_FALLBACK = {   # name -> (dimension, factor to SI base)
    "m": ("L", 1.0), "mm": ("L", 1e-3), "cm": ("L", 1e-2), "km": ("L", 1e3), "in": ("L", 0.0254),
    "ft": ("L", 0.3048), "yd": ("L", 0.9144), "mi": ("L", 1609.344),
    "m2": ("A", 1.0), "mm2": ("A", 1e-6), "cm2": ("A", 1e-4), "ft2": ("A", 0.09290304), "in2": ("A", 6.4516e-4),
    "ha": ("A", 1e4), "acre": ("A", 4046.8564224),
    "m3": ("V", 1.0), "l": ("V", 1e-3), "ft3": ("V", 0.028316846592), "gal": ("V", 0.003785411784),
    "pa": ("P", 1.0), "kpa": ("P", 1e3), "mpa": ("P", 1e6), "bar": ("P", 1e5), "psi": ("P", 6894.757293168),
    "psf": ("P", 47.88025898), "ksi": ("P", 6894757.293168), "inh2o": ("P", 249.08891), "atm": ("P", 101325.0),
    "n": ("F", 1.0), "kn": ("F", 1e3), "lbf": ("F", 4.4482216152605), "kip": ("F", 4448.2216152605),
    "w": ("W", 1.0), "kw": ("W", 1e3), "mw": ("W", 1e6), "hp": ("W", 745.69987158227), "btu/h": ("W", 0.29307107017),
    "ton_ref": ("W", 3516.8528421),
    "kg": ("M", 1.0), "g": ("M", 1e-3), "lb": ("M", 0.45359237),
    "m3/s": ("Q", 1.0), "l/s": ("Q", 1e-3), "cfm": ("Q", 4.719474432e-4), "gpm": ("Q", 6.30901964e-5),
    "cfs": ("Q", 0.028316846592), "m3/h": ("Q", 1 / 3600),
    "n.m": ("E", 1.0), "kn.m": ("E", 1e3), "kip.ft": ("E", 1355.8179483314),
}


@calc("unit_convert", D, "Convert between units",
      "Convert a value between units (pint when available, built-in table otherwise). Temperatures: degC, degF, K.",
      "value_out = value_in * factor(from) / factor(to)",
      [I("value", "num", "from unit", "value to convert"), I("from_unit", "str", "-", "e.g. 'ft', 'psi', 'gpm', 'Btu/h', 'degF'"),
       I("to_unit", "str", "-", "e.g. 'm', 'kPa', 'L/s', 'W', 'degC'")],
      "to unit", "pint / SI definitions", "any unit slip risk: US customary vs SI, flow, pressure, power",
      "check the exact unit meaning (US gallon vs imperial, short ton vs refrigeration ton, kip = 1000 lbf)",
      ("convert", "units", "si", "imperial", "metric"))
def unit_convert(value: float, from_unit: str, to_unit: str) -> dict:
    try:
        import pint
        ureg = _ureg(pint)
        out = ureg.Quantity(value, from_unit).to(to_unit).magnitude
        return R(out, to_unit, [f"{g6(value)} {from_unit} = {g6(out)} {to_unit} (pint)"])
    except ImportError:
        pass
    except Exception as e:
        # Both units known to pint but incompatible: that is a real error. Units pint does not define
        # (gpm, cfm, psf, kip, ton_ref ...) fall through to the built-in table below.
        if type(e).__name__ in ("DimensionalityError", "OffsetUnitCalculusError"):
            raise ValueError(f"cannot convert {from_unit} to {to_unit}: {e}")
    f, t = from_unit.lower(), to_unit.lower()
    if f in _TEMPS and t in _TEMPS:
        out = _from_kelvin(_to_kelvin(value, f), t)
        return R(out, to_unit, [f"{g6(value)} {from_unit} = {g6(out)} {to_unit}"])
    need(f in _FALLBACK and t in _FALLBACK, f"unknown unit {from_unit!r} or {to_unit!r} (pint not installed)")
    need(_FALLBACK[f][0] == _FALLBACK[t][0], f"{from_unit} and {to_unit} measure different things")
    out = value * _FALLBACK[f][1] / _FALLBACK[t][1]
    return R(out, to_unit, [f"{g6(value)} {from_unit} = {g6(out)} {to_unit}"])


_TEMPS = ("degc", "degf", "k")


def _to_kelvin(v: float, u: str) -> float:
    return {"k": v, "degc": v + 273.15, "degf": (v + 459.67) * 5.0 / 9.0}[u]


def _from_kelvin(k: float, u: str) -> float:
    return {"k": k, "degc": k - 273.15, "degf": k * 9.0 / 5.0 - 459.67}[u]


_UREG = None


def _ureg(pint):
    global _UREG
    if _UREG is None:
        _UREG = pint.UnitRegistry()
    return _UREG


# ------------------------------------------------------------------------------------- tolerance stacks
@calc("tolerance_stack", D, "Tolerance stack-up (worst case and RSS)",
      "Gap or total dimension from a chain of toleranced parts, worst-case and root-sum-square.",
      "gap = sum(sign_i * nominal_i); worst = sum(tol_i); rss = sqrt(sum(tol_i^2))",
      [I("items", "list", "[[nominal, tol_plus, tol_minus, sign], ...]",
         "each part: nominal, plus tolerance, minus tolerance (both positive numbers), sign +1 or -1 for its direction in the loop"),
       I("required_min", "num", "same as nominal", "required minimum gap, optional (use -1e300 to skip)", -1e300),
       I("required_max", "num", "same as nominal", "required maximum gap, optional (use 1e300 to skip)", 1e300)],
      "same as nominal", "ASME Y14.5 tolerance analysis (worst case, statistical)",
      "fit and clearance of assemblies, equipment on supports, anchor/slot fits, stacked dimensions on a drawing",
      "RSS assumes independent, centred, roughly normal variation; use worst case when the requirement is hard",
      ("tolerance", "stack", "fit", "clearance", "cad", "mm"))
def tolerance_stack(items: list, required_min: float, required_max: float) -> dict:
    need(items, "items is empty")
    nom = lo = hi = rss_sq = 0.0
    for it in items:
        need(len(it) == 4, "each item must be [nominal, tol_plus, tol_minus, sign]")
        n, tp, tm, s = (float(x) for x in it)
        need(tp >= 0 and tm >= 0, "tolerances are positive numbers")
        need(s in (1.0, -1.0), "sign must be +1 or -1")
        nom += s * n
        if s > 0:
            hi += s * n + tp
            lo += s * n - tm
        else:
            hi += s * n + tm      # a subtracted part at its minimum raises the gap
            lo += s * n - tp
        rss_sq += max(tp, tm) ** 2
    rss = math.sqrt(rss_sq)
    warn = []
    if lo < required_min:
        warn.append(f"worst-case minimum {g6(lo)} is below the required minimum {g6(required_min)}")
    if hi > required_max:
        warn.append(f"worst-case maximum {g6(hi)} exceeds the required maximum {g6(required_max)}")
    return R(nom, "same as nominal", [f"nominal {g6(nom)}; worst case [{g6(lo)}, {g6(hi)}]; RSS +/- {g6(rss)}"], warn,
             worst_min=lo, worst_max=hi, rss_plus_minus=rss)
