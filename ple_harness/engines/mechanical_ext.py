"""Mechanical additions: cooling towers, pump operating point, Hazen-Williams, pressure-equipment thickness, chiller metrics.

Allowable stresses, joint efficiencies, specific gravities, C factors and corrosion allowances are inputs from the task's
documents; nothing is stored here.
"""
from __future__ import annotations

import math

from .core import I, R, calc, g6, need, nonneg, positive

D = "mechanical"
G = 9.80665
KW_PER_TON = 3.516853     # 12 000 Btu/h


@calc("cooling_tower_performance", D, "Cooling tower heat rejection, range, approach and water use",
      "Heat rejected, range, approach, evaporation, blowdown and make-up water for a given flow and temperatures.",
      "Q = rho V cp (Thot - Tcold); range = Thot - Tcold; approach = Tcold - Twb; E = Q / hfg; "
      "B = E/(COC - 1) - drift; make-up = E + B + drift = E COC/(COC - 1)",
      [I("flow_m3s", "num", "m3/s", "circulating water flow"), I("t_hot_c", "num", "degC", "hot (entering) water temperature"),
       I("t_cold_c", "num", "degC", "cold (leaving) water temperature"), I("t_wb_c", "num", "degC", "design entering wet-bulb temperature"),
       I("cycles", "num", "-", "cycles of concentration COC", 4.0, lo=1.5, hi=12),
       I("drift_frac", "num", "-", "drift loss as a fraction of circulating flow", 0.0, lo=0, hi=0.01),
       I("rho", "num", "kg/m3", "water density", 995.0), I("cp_kj_kgk", "num", "kJ/kg/K", "specific heat", 4.18),
       I("hfg_kj_kg", "num", "kJ/kg", "latent heat of evaporation", 2430.0)],
      "kW", "cooling tower heat and mass balance (CTI / ASHRAE Handbook)", "tower selection, make-up water and life-cycle cost",
      "the evaporation loss uses full latent heat; manufacturer ratings at off-design wet-bulb or flow need the vendor curves from the task",
      ("cooling tower", "range", "approach", "evaporation", "blowdown", "makeup", "heat rejection", "water use"))
def cooling_tower_performance(flow_m3s: float, t_hot_c: float, t_cold_c: float, t_wb_c: float, cycles: float,
                              drift_frac: float, rho: float, cp_kj_kgk: float, hfg_kj_kg: float) -> dict:
    positive(flow_m3s=flow_m3s, rho=rho, cp_kj_kgk=cp_kj_kgk, hfg_kj_kg=hfg_kj_kg)
    need(t_hot_c > t_cold_c, "t_hot_c must exceed t_cold_c")
    need(cycles > 1, "cycles of concentration must be > 1")
    rng, app = t_hot_c - t_cold_c, t_cold_c - t_wb_c
    need(app > 0, "cold water temperature must be above the wet-bulb temperature")
    m = flow_m3s * rho
    q = m * cp_kj_kgk * rng
    evap = q / hfg_kj_kg
    drift = drift_frac * m
    blow = evap / (cycles - 1) - drift
    warn = ["drift exceeds the blowdown the cycles require: the actual cycles will be higher than stated"] if blow < 0 else []
    blow = max(blow, 0.0)
    makeup = evap + blow + drift
    return R(q, "kW", [f"range = {g6(rng)} K; approach = {g6(app)} K; Q = {g6(q)} kW; evaporation = {g6(evap)} kg/s",
                       f"blowdown = {g6(blow)} kg/s; make-up = {g6(makeup)} kg/s"], warnings=warn,
             range_k=rng, approach_k=app, evaporation_kg_s=evap, drift_kg_s=drift, blowdown_kg_s=blow, makeup_kg_s=makeup,
             makeup_m3_h=makeup / rho * 3600)


@calc("system_curve_from_point", D, "System-curve coefficient from one duty point",
      "K for a friction-dominated system curve H = H_static + K Q^2 from the dynamic head at a known flow.",
      "K = H_dynamic / Q^2",
      [I("h_dynamic_m", "num", "m", "friction + fittings + equipment head at the flow (static head EXCLUDED)"),
       I("q_m3s", "num", "m3/s", "flow at that head")],
      "m/(m3/s)^2", "turbulent flow, head loss proportional to Q^2", "input for pump_operating_point",
      "valid when losses are turbulent; control valves at a fixed position behave the same, a closing valve does not",
      ("system curve", "pump", "friction", "operating point"))
def system_curve_from_point(h_dynamic_m: float, q_m3s: float) -> dict:
    positive(h_dynamic_m=h_dynamic_m, q_m3s=q_m3s)
    k = h_dynamic_m / q_m3s ** 2
    return R(k, "m/(m3/s)^2", [f"K = {g6(h_dynamic_m)} / {g6(q_m3s)}^2 = {g6(k)}"])


@calc("pump_operating_point", D, "Pump and system curve intersection",
      "Operating flow and head where H_pump = a0 + a1 Q + a2 Q^2 meets H_system = H_static + K Q^2; shaft power if efficiency is given.",
      "(a2 - K) Q^2 + a1 Q + (a0 - H_static) = 0, positive root; P = rho g Q H / eff",
      [I("a0", "num", "m", "pump shutoff head (curve intercept)"), I("a1", "num", "m/(m3/s)", "linear coefficient"),
       I("a2", "num", "m/(m3/s)^2", "quadratic coefficient (negative for a normal curve)"),
       I("h_static_m", "num", "m", "static head of the system"), I("k_sys", "num", "m/(m3/s)^2", "system-curve coefficient K"),
       I("eff", "num", "-", "pump efficiency at the operating point (0 = skip power)", 0.0, lo=0, hi=1),
       I("rho", "num", "kg/m3", "fluid density", 1000.0)],
      "m3/s", "pump and system curve intersection", "check that a pump delivers the required flow and stays within its allowed range",
      "one pump only; parallel pumps need the combined curve (add flows at equal head); efficiency must be read at the resulting flow",
      ("pump", "operating point", "system curve", "duty point", "flow", "head"))
def pump_operating_point(a0: float, a1: float, a2: float, h_static_m: float, k_sys: float, eff: float, rho: float) -> dict:
    nonneg(k_sys=k_sys, h_static_m=h_static_m)
    a, b, c = a2 - k_sys, a1, a0 - h_static_m
    need(c > 0, "pump shutoff head is below the static head: the pump cannot deliver any flow")
    if abs(a) < 1e-12:
        need(b < 0, "degenerate curves: no intersection")
        q = -c / b
    else:
        disc = b * b - 4 * a * c
        need(disc >= 0, "the curves do not intersect")
        roots = [(-b + s * math.sqrt(disc)) / (2 * a) for s in (1, -1)]
        pos = [x for x in roots if x > 0]
        need(pos, "no positive flow at the intersection")
        q = max(pos)
    h = h_static_m + k_sys * q * q
    out = dict(head_m=h)
    trace = [f"Q = {g6(q)} m3/s; H = {g6(h)} m"]
    if eff > 0:
        p = rho * G * q * h / eff
        out["power_w"] = p
        trace.append(f"shaft power = {g6(p)} W")
    return R(q, "m3/s", trace, **out)


@calc("hazen_williams_headloss", D, "Hazen-Williams friction loss in a water pipe",
      "Head loss (SI) or pressure loss (US) in a pipe flowing full, and the velocity.",
      "SI: hf = 10.67 L Q^1.852 / (C^1.852 d^4.87) (m; Q m3/s, d m, L m); "
      "US: p = 4.52 L Q^1.85 / (C^1.85 d^4.87) (psi; Q gpm, d in, L ft)",
      [I("q", "num", "m3/s or gpm", "flow"), I("d", "num", "m or in", "inside diameter (SI metres; US INCHES)"),
       I("length", "num", "m or ft", "pipe length"), I("c", "num", "-", "Hazen-Williams C from the task's table", lo=40, hi=160),
       I("units", "str", "si|ip", "unit system", "si")],
      "m (si) or psi (ip)", "Hazen-Williams equation (NFPA 13 form for US units)", "sprinkler, fire water, domestic and water-main sizing",
      "water at about 15 degC only; use pipe_pressure_drop (Darcy-Weisbach) for other fluids; add fittings as equivalent length",
      ("hazen williams", "friction loss", "sprinkler", "water main", "fire", "head loss", "pressure loss"))
def hazen_williams_headloss(q: float, d: float, length: float, c: float, units: str) -> dict:
    positive(q=q, d=d, length=length, c=c)
    need(units in ("si", "ip"), "units must be si or ip")
    if units == "si":
        hf = 10.67 * length * q ** 1.852 / (c ** 1.852 * d ** 4.87)
        v = 4 * q / (math.pi * d * d)
        return R(hf, "m", [f"hf = {g6(hf)} m; v = {g6(v)} m/s"], velocity=v, gradient=hf / length)
    p = 4.52 * length * q ** 1.85 / (c ** 1.85 * d ** 4.87)
    v = (q * 231.0 / 60.0) / (math.pi * d * d / 4) / 12.0
    return R(p, "psi", [f"p = {g6(p)} psi; v = {g6(v)} ft/s"], velocity=v, gradient=p / length)


@calc("pressure_vessel_shell_thickness", D, "Minimum shell thickness under internal pressure (ASME VIII-1 UG-27 form)",
      "Required wall thickness of a cylindrical shell (hoop or longitudinal) or a sphere from the inside radius.",
      "cylinder hoop: t = P R / (S E - 0.6 P); cylinder longitudinal: t = P R / (2 S E + 0.4 P); sphere: t = P R / (2 S E - 0.2 P); + corrosion allowance",
      [I("p", "num", "pressure unit", "design pressure"), I("r", "num", "length", "INSIDE radius (corroded condition)"),
       I("s", "num", "pressure unit", "allowable stress at design temperature, same unit as p"),
       I("e", "num", "-", "joint efficiency", 1.0, lo=0.3, hi=1.0), I("ca", "num", "length", "corrosion allowance (same length unit as r)", 0.0),
       I("kind", "str", "hoop|longitudinal|sphere", "which stress governs the formula", "hoop")],
      "length", "ASME BPVC Section VIII Division 1, UG-27 (thin-wall formulas)", "tank, vessel and header wall-thickness review",
      "thin-wall limits t <= R/2 and P <= 0.385 SE (hoop) are checked as warnings; for a cylinder both hoop and longitudinal must be "
      "checked and the larger governs; the task's code edition and any minimum thickness rule also apply",
      ("pressure vessel", "shell thickness", "hoop", "wall thickness", "asme", "tank", "internal pressure"))
def pressure_vessel_shell_thickness(p: float, r: float, s: float, e: float, ca: float, kind: str) -> dict:
    positive(p=p, r=r, s=s, e=e)
    nonneg(ca=ca)
    se = s * e
    warn: list[str] = []
    if kind == "hoop":
        need(se > 0.6 * p, "pressure too high for the thin-wall formula")
        t = p * r / (se - 0.6 * p)
        if p > 0.385 * se:
            warn.append("P > 0.385 SE: thick-wall formulas apply")
    elif kind == "longitudinal":
        t = p * r / (2 * se + 0.4 * p)
        if p > 1.25 * se:
            warn.append("P > 1.25 SE: thick-wall formulas apply")
    elif kind == "sphere":
        t = p * r / (2 * se - 0.2 * p)
        need(2 * se > 0.2 * p, "pressure too high for the thin-wall formula")
        if p > 0.665 * se:
            warn.append("P > 0.665 SE: thick-wall formulas apply")
    else:
        raise ValueError("kind must be hoop, longitudinal or sphere")
    if t > r / 2:
        warn.append("t > R/2: thin-wall formula not valid")
    return R(t + ca, "length", [f"t = {g6(t)} (pressure only); + CA {g6(ca)} = {g6(t + ca)}"], warnings=warn, t_pressure=t)


@calc("pipe_wall_thickness_b31_3", D, "Pipe pressure-design thickness (ASME B31.3 form)",
      "Pressure design thickness, minimum required with allowances, and the nominal wall to order after mill tolerance.",
      "t = P D / (2 (S E W + P Y)); tm = t + c; t_nominal >= tm / (1 - mill tolerance)",
      [I("p", "num", "pressure unit", "internal design gauge pressure"), I("d_out", "num", "length", "OUTSIDE diameter"),
       I("s", "num", "pressure unit", "allowable stress at design temperature"), I("e", "num", "-", "quality factor E", 1.0, lo=0.3, hi=1.0),
       I("w", "num", "-", "weld joint strength reduction factor", 1.0, lo=0.3, hi=1.0),
       I("y", "num", "-", "coefficient Y (0.4 for ferritic steel below 482 degC)", 0.4, lo=0, hi=0.7),
       I("c", "num", "length", "sum of mechanical, corrosion and erosion allowances", 0.0),
       I("mill_tol", "num", "-", "mill under-tolerance fraction (0.125 for seamless)", 0.125, lo=0, hi=0.3)],
      "length", "ASME B31.3 Process Piping, equation 3a (t < D/6)", "pipe and header wall-thickness checks",
      "valid for t < D/6; the code edition, the Y table and the schedule list come from the task; order the next standard wall at or above the result",
      ("pipe thickness", "b31.3", "wall thickness", "schedule", "pressure design", "process piping"))
def pipe_wall_thickness_b31_3(p: float, d_out: float, s: float, e: float, w: float, y: float, c: float, mill_tol: float) -> dict:
    positive(p=p, d_out=d_out, s=s)
    nonneg(c=c)
    t = p * d_out / (2 * (s * e * w + p * y))
    tm = t + c
    tn = tm / (1 - mill_tol)
    warn = ["t >= D/6: the straight-pipe formula needs the thick-wall alternative"] if t >= d_out / 6 else []
    return R(tn, "length", [f"t = {g6(t)}; tm = {g6(tm)}; nominal >= {g6(tn)}"], warnings=warn, t_pressure=t, t_min_required=tm)


@calc("tank_shell_thickness_api650", D, "Storage tank shell course thickness (API 650 one-foot method)",
      "Design and hydrostatic-test thickness of one shell course at a given liquid level.",
      "SI: td = 4.9 D (H - 0.3) G / Sd + CA, tt = 4.9 D (H - 0.3) / St (mm; D m, H m, S MPa); "
      "US: td = 2.6 D (H - 1) G / Sd + CA, tt = 2.6 D (H - 1) / St (in; D ft, H ft, S psi)",
      [I("d", "num", "m or ft", "nominal tank diameter"),
       I("h", "num", "m or ft", "design liquid level above the BOTTOM of the course being checked"),
       I("g", "num", "-", "design specific gravity of the liquid"),
       I("sd", "num", "MPa or psi", "allowable design stress"), I("st", "num", "MPa or psi", "allowable hydrostatic-test stress"),
       I("ca", "num", "mm or in", "corrosion allowance", 0.0), I("units", "str", "si|ip", "unit system", "si")],
      "mm (si) or in (ip)", "API 650 section 5.6.3 (one-foot method)", "tank shell-thickness review by course",
      "limited to D <= 61 m (200 ft) and L/H <= 1000/6 by the standard; the result is the thicker of design and test thickness; the "
      "code's nominal minimum thickness by diameter and the plate sizes come from the task",
      ("tank", "shell thickness", "api 650", "one foot method", "storage tank", "course", "hydrostatic test"))
def tank_shell_thickness_api650(d: float, h: float, g: float, sd: float, st: float, ca: float, units: str) -> dict:
    positive(d=d, h=h, g=g, sd=sd, st=st)
    nonneg(ca=ca)
    need(units in ("si", "ip"), "units must be si or ip")
    if units == "si":
        need(h > 0.3, "h must exceed 0.3 m")
        td = 4.9 * d * (h - 0.3) * g / sd + ca
        tt = 4.9 * d * (h - 0.3) / st
        warn = ["D > 61 m: the one-foot method is not permitted"] if d > 61 else []
        u = "mm"
    else:
        need(h > 1, "h must exceed 1 ft")
        td = 2.6 * d * (h - 1) * g / sd + ca
        tt = 2.6 * d * (h - 1) / st
        warn = ["D > 200 ft: the one-foot method is not permitted"] if d > 200 else []
        u = "in"
    gov = max(td, tt)
    return R(gov, u, [f"td = {g6(td)}; tt = {g6(tt)}; governing = {g6(gov)} {u}"], warnings=warn, t_design=td, t_test=tt)


@calc("cop_convert", D, "Chiller efficiency metric conversion",
      "Convert between COP, kW per ton and EER.",
      "kW/ton = 3.51685 / COP; EER = 3.41214 COP",
      [I("value", "num", "-", "the efficiency figure to convert"), I("kind", "str", "cop|kw_per_ton|eer", "what `value` is")],
      "COP", "definitions (1 ton = 12000 Btu/h = 3.51685 kW)", "compare chillers and heat pumps on one basis for energy cost",
      "full-load and part-load (IPLV/NPLV) figures are different numbers: do not mix them",
      ("cop", "eer", "kw per ton", "chiller", "efficiency", "heat pump"))
def cop_convert(value: float, kind: str) -> dict:
    positive(value=value)
    if kind == "cop":
        cop = value
    elif kind == "kw_per_ton":
        cop = KW_PER_TON / value
    elif kind == "eer":
        cop = value / 3.412142
    else:
        raise ValueError("kind must be cop, kw_per_ton or eer")
    return R(cop, "COP", [f"COP = {g6(cop)}; kW/ton = {g6(KW_PER_TON / cop)}; EER = {g6(3.412142 * cop)}"],
             kw_per_ton=KW_PER_TON / cop, eer=3.412142 * cop)
