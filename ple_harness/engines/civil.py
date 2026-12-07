"""Site drainage, open-channel and pipe hydraulics, geotechnical settlement and capacity, earth pressure, earthwork.

Soil and rainfall parameters are inputs from the task's geotechnical report or design criteria; nothing site specific is stored.
"""
from __future__ import annotations

import math

from .core import I, R, calc, g6, need, nonneg, positive

D = "civil"
G = 9.80665


def _k_manning(units: str) -> float:
    need(units in ("si", "ip"), "units must be si or ip")
    return 1.0 if units == "si" else 1.486


# ------------------------------------------------------------------------------------- hydraulics
@calc("manning_full_pipe", D, "Full-flow capacity of a circular pipe (Manning)",
      "Capacity and velocity of a circular pipe flowing full.",
      "Q = (k/n) A R^(2/3) S^(1/2); A = pi d^2/4; R = d/4; k = 1 (SI, m) or 1.486 (US, ft)",
      [I("d", "num", "m or ft", "inside diameter"), I("n", "num", "-", "Manning roughness from the task's table"),
       I("slope", "num", "m/m", "pipe slope"), I("units", "str", "si|ip", "unit system", "si")],
      "m3/s or cfs", "Manning equation", "storm and sanitary sewer capacity checks", "full flow only; use manning_circular_depth for partial flow", ("manning", "pipe", "capacity", "storm", "sewer", "drainage", "full flow"))
def manning_full_pipe(d: float, n: float, slope: float, units: str) -> dict:
    positive(d=d, n=n, slope=slope)
    k = _k_manning(units)
    a, r = math.pi * d * d / 4, d / 4
    q = k / n * a * r ** (2 / 3) * math.sqrt(slope)
    return R(q, "m3/s" if units == "si" else "cfs", [f"A = {g6(a)}, R = {g6(r)}; Q = {g6(q)}; V = {g6(q / a)}"], velocity=q / a)


def _circ(y: float, d: float):
    th = 2 * math.acos(1 - 2 * y / d)
    a = d * d / 8 * (th - math.sin(th))
    p = d * th / 2
    t = d * math.sin(th / 2)
    return a, p, t


@calc("manning_circular_depth", D, "Normal depth in a partly full circular pipe",
      "Depth, velocity and Froude number of partial flow in a circular pipe for a given discharge.",
      "solve (k/n) A R^(2/3) S^(1/2) = Q for depth y in the lower (rising) branch of the capacity curve",
      [I("q", "num", "m3/s or cfs", "design discharge"), I("d", "num", "m or ft", "pipe diameter"), I("n", "num", "-", "Manning n"),
       I("slope", "num", "m/m", "pipe slope"), I("units", "str", "si|ip", "unit system", "si")],
      "m or ft", "Manning equation, circular segment geometry", "check depth ratio, velocity limits and flow regime in sewers and culverts",
      "fails when Q exceeds the pipe's maximum open-channel capacity (about 107.6 percent of full flow at 0.938 d)", ("manning", "depth", "partial flow", "velocity", "froude", "pipe", "sewer", "storm"))
def manning_circular_depth(q: float, d: float, n: float, slope: float, units: str) -> dict:
    positive(q=q, d=d, n=n, slope=slope)
    k = _k_manning(units)

    def flow(y: float) -> float:
        a, p, _ = _circ(y, d)
        return k / n * a * (a / p) ** (2 / 3) * math.sqrt(slope)

    ymax = 0.938 * d
    need(q <= flow(ymax), f"discharge exceeds the pipe's open-channel capacity {g6(flow(ymax))}")
    lo, hi = 1e-9 * d, ymax
    for _ in range(100):
        mid = (lo + hi) / 2
        if flow(mid) < q:
            lo = mid
        else:
            hi = mid
    y = (lo + hi) / 2
    a, p, t = _circ(y, d)
    g = G if units == "si" else 32.174
    v = q / a
    fr = v / math.sqrt(g * a / t)
    warn = [f"depth is {g6(y / d * 100)} percent of the diameter"] if y / d > 0.8 else []
    return R(y, "m or ft", [f"y = {g6(y)} (y/D = {g6(y / d)}); V = {g6(v)}; Froude = {g6(fr)}"], warn,
             y_over_d=y / d, velocity=v, froude=fr, area=a)


@calc("manning_trapezoid_depth", D, "Normal depth in a trapezoidal channel or swale",
      "Depth, velocity and Froude number of uniform flow in a trapezoidal (or rectangular, or triangular) channel.",
      "solve (k/n) A R^(2/3) S^(1/2) = Q; A = (b + z y) y; P = b + 2 y sqrt(1 + z^2)",
      [I("q", "num", "m3/s or cfs", "design discharge"), I("b", "num", "m or ft", "bottom width (0 for a V-ditch)"),
       I("z", "num", "-", "side slope, horizontal per 1 vertical (0 for rectangular)"), I("n", "num", "-", "Manning n"),
       I("slope", "num", "m/m", "channel slope"), I("units", "str", "si|ip", "unit system", "si")],
      "m or ft", "Manning equation", "ditches, swales, channels", "no freeboard added: add the task's required freeboard to the depth", ("manning", "channel", "swale", "ditch", "normal depth", "drainage"))
def manning_trapezoid_depth(q: float, b: float, z: float, n: float, slope: float, units: str) -> dict:
    positive(q=q, n=n, slope=slope)
    nonneg(b=b, z=z)
    need(b > 0 or z > 0, "give a bottom width or a side slope")
    k = _k_manning(units)

    def flow(y: float) -> float:
        a = (b + z * y) * y
        p = b + 2 * y * math.sqrt(1 + z * z)
        return k / n * a * (a / p) ** (2 / 3) * math.sqrt(slope)

    lo, hi = 1e-9, 1.0
    while flow(hi) < q:
        hi *= 2
        need(hi < 1e4, "no solution below 10000 depth units")
    for _ in range(100):
        mid = (lo + hi) / 2
        if flow(mid) < q:
            lo = mid
        else:
            hi = mid
    y = (lo + hi) / 2
    a = (b + z * y) * y
    t = b + 2 * z * y
    g = G if units == "si" else 32.174
    fr = (q / a) / math.sqrt(g * a / t)
    return R(y, "m or ft", [f"y = {g6(y)}; V = {g6(q / a)}; Froude = {g6(fr)}"], velocity=q / a, froude=fr, area=a, top_width=t)


@calc("critical_depth_rect", D, "Critical depth in a rectangular channel",
      "Critical depth and critical velocity.",
      "yc = (Q^2 / (g b^2))^(1/3)",
      [I("q", "num", "m3/s or cfs", "discharge"), I("b", "num", "m or ft", "channel width"), I("units", "str", "si|ip", "unit system", "si")],
      "m or ft", "open-channel hydraulics", "subcritical versus supercritical checks", "", ("critical depth", "froude", "channel", "supercritical"))
def critical_depth_rect(q: float, b: float, units: str) -> dict:
    positive(q=q, b=b)
    g = G if units == "si" else 32.174
    yc = (q * q / (g * b * b)) ** (1 / 3)
    return R(yc, "m or ft", [f"yc = {g6(yc)}; Vc = {g6(q / (b * yc))}"], velocity_c=q / (b * yc))


@calc("rational_method", D, "Rational method peak runoff",
      "Peak discharge from runoff coefficient, rainfall intensity and area.",
      "SI: Q = C i A / 360 (m3/s; i mm/h, A ha); US: Q = C i A (cfs; i in/h, A acres)",
      [I("c", "num", "-", "runoff coefficient from the task's table (0..1)"), I("i", "num", "mm/h or in/h", "rainfall intensity at tc for the design storm"),
       I("area", "num", "ha or acres", "drainage area"), I("units", "str", "si|ip", "unit system", "si")],
      "m3/s or cfs", "rational method", "small-catchment peak flow for inlets and storm drains", "composite C is the area-weighted average; valid for small catchments (typically below about 80 ha)", ("rational", "runoff", "peak flow", "storm", "drainage", "inlet"))
def rational_method(c: float, i: float, area: float, units: str) -> dict:
    positive(c=c, i=i, area=area)
    need(c <= 1, "c must be <= 1")
    q = c * i * area / 360.0 if units == "si" else c * i * area
    return R(q, "m3/s" if units == "si" else "cfs", [f"Q = {g6(q)}"])


@calc("kirpich_tc", D, "Time of concentration (Kirpich)",
      "Time of concentration for small, steep catchments.",
      "SI: tc = 0.0195 L^0.77 S^-0.385 (L m, tc min); US: tc = 0.0078 L^0.77 S^-0.385 (L ft)",
      [I("length", "num", "m or ft", "flow path length"), I("slope", "num", "m/m", "average slope"), I("units", "str", "si|ip", "unit system", "si")],
      "min", "Kirpich 1940", "tc for the rational method", "use the method the task specifies (TR-55 sheet/shallow/channel flow, FAA, Kerby): this is one common option", ("time of concentration", "tc", "kirpich", "runoff"))
def kirpich_tc(length: float, slope: float, units: str) -> dict:
    positive(length=length, slope=slope)
    c = 0.0195 if units == "si" else 0.0078
    tc = c * length ** 0.77 * slope ** -0.385
    return R(tc, "min", [f"tc = {g6(tc)} min"])


@calc("idf_intensity", D, "Rainfall intensity from IDF coefficients",
      "Intensity from a three-parameter IDF curve.",
      "i = a / (tc + b)^c",
      [I("a", "num", "-", "coefficient from the task's IDF table"), I("b", "num", "min", "coefficient"), I("c", "num", "-", "exponent"), I("tc_min", "num", "min", "duration")],
      "mm/h or in/h (as the coefficients define)", "IDF relationship", "intensity for the rational method", "coefficients come from local data in the task", ("idf", "intensity", "rainfall", "storm"))
def idf_intensity(a: float, b: float, c: float, tc_min: float) -> dict:
    positive(a=a, c=c, tc_min=tc_min)
    nonneg(b=b)
    i = a / (tc_min + b) ** c
    return R(i, "as coefficients", [f"i = {g6(a)} / ({g6(tc_min)} + {g6(b)})^{g6(c)} = {g6(i)}"])


@calc("scs_runoff", D, "SCS curve number runoff depth",
      "Runoff depth from rainfall depth and curve number.",
      "S = 1000/CN - 10 (in) or 25400/CN - 254 (mm); Ia = 0.2 S; Q = (P - Ia)^2 / (P - Ia + S) for P > Ia",
      [I("p", "num", "in or mm", "rainfall depth"), I("cn", "num", "-", "curve number from the task's table (30..100)"),
       I("units", "str", "in|mm", "depth unit", "in"), I("ia_ratio", "num", "-", "initial abstraction ratio", 0.2)],
      "in or mm", "NRCS TR-55 / NEH Part 630 Chapter 10", "runoff volume, detention sizing inputs", "", ("scs", "curve number", "runoff", "tr-55", "cn"))
def scs_runoff(p: float, cn: float, units: str, ia_ratio: float) -> dict:
    positive(p=p, cn=cn)
    need(30 <= cn <= 100, "cn must be 30..100")
    s = 1000.0 / cn - 10.0 if units == "in" else 25400.0 / cn - 254.0
    ia = ia_ratio * s
    q = 0.0 if p <= ia else (p - ia) ** 2 / (p - ia + s)
    return R(q, units, [f"S = {g6(s)}; Ia = {g6(ia)}; Q = {g6(q)}"], s=s, ia=ia)


@calc("orifice_flow", D, "Orifice discharge",
      "Flow through a submerged or free orifice from head.",
      "Q = Cd A sqrt(2 g h)",
      [I("cd", "num", "-", "discharge coefficient (about 0.6 for a sharp-edged orifice)"), I("area", "num", "m2 or ft2", "orifice area"),
       I("head", "num", "m or ft", "head on the orifice centreline"), I("units", "str", "si|ip", "unit system", "si")],
      "m3/s or cfs", "orifice equation", "detention outlet sizing, drains", "", ("orifice", "outlet", "detention", "discharge"))
def orifice_flow(cd: float, area: float, head: float, units: str) -> dict:
    positive(cd=cd, area=area, head=head)
    g = G if units == "si" else 32.174
    q = cd * area * math.sqrt(2 * g * head)
    return R(q, "m3/s" if units == "si" else "cfs", [f"Q = {g6(q)}"])


@calc("weir_rect", D, "Rectangular sharp-crested weir discharge",
      "Flow over a rectangular weir with end contractions.",
      "Q = Cw (L - 0.1 n H) H^1.5; Cw = 3.33 (US) or 1.84 (SI)",
      [I("length", "num", "m or ft", "crest length"), I("head", "num", "m or ft", "head over the crest"),
       I("units", "str", "si|ip", "unit system", "si"), I("n_contractions", "int", "-", "end contractions (0, 1 or 2)", 0), I("cw", "num", "-", "override coefficient (0 = default)", 0.0)],
      "m3/s or cfs", "Francis weir formula", "detention and spillway outlet checks", "free-flow only; submergence needs correction", ("weir", "outlet", "spillway", "detention"))
def weir_rect(length: float, head: float, units: str, n_contractions: int, cw: float) -> dict:
    positive(length=length, head=head)
    c = cw if cw > 0 else (1.84 if units == "si" else 3.33)
    le = length - 0.1 * n_contractions * head
    need(le > 0, "effective length is not positive")
    q = c * le * head ** 1.5
    return R(q, "m3/s" if units == "si" else "cfs", [f"Q = {g6(c)} * {g6(le)} * {g6(head)}^1.5 = {g6(q)}"])


@calc("slope_and_invert", D, "Slope and invert elevations",
      "Slope between two points, or downstream invert from upstream invert, slope and length.",
      "slope = (z_up - z_down) / L; z_down = z_up - slope L",
      [I("z_up", "num", "m or ft", "upstream invert or ground elevation"), I("length", "num", "m or ft", "horizontal length"),
       I("z_down", "num", "m or ft", "downstream elevation (leave blank value -9999 to compute it from slope)", -9999.0),
       I("slope", "num", "m/m", "slope to apply when z_down is not given", 0.0)],
      "m/m or elevation", "geometry", "gravity pipe inverts, grading slopes, drainage falls", "report slope as a ratio; multiply by 100 for percent", ("slope", "invert", "grade", "grading", "elevation", "fall"))
def slope_and_invert(z_up: float, length: float, z_down: float, slope: float) -> dict:
    positive(length=length)
    if z_down > -9000:
        s = (z_up - z_down) / length
        return R(s, "m/m", [f"slope = {g6(s)} = {g6(s * 100)} percent"], percent=s * 100)
    zd = z_up - slope * length
    return R(zd, "elevation", [f"z_down = {g6(zd)}"])


@calc("earthwork_average_end_area", D, "Earthwork volume by average end area",
      "Cut or fill volume between stations from cross-section areas.",
      "V = sum((A1 + A2)/2 * dL)",
      [I("sections", "list", "[[station, area], ...]", "stations (length) and cross-section areas (length^2), in order")],
      "length^3", "average end area method", "cut and fill quantities", "overestimates for sections of very different area; use the prismoidal correction when required", ("earthwork", "cut", "fill", "volume", "grading", "quantities"))
def earthwork_average_end_area(sections: list) -> dict:
    need(len(sections) >= 2, "need at least two sections")
    s = sorted((float(a), float(b)) for a, b in sections)
    v = sum((s[k][1] + s[k + 1][1]) / 2 * (s[k + 1][0] - s[k][0]) for k in range(len(s) - 1))
    return R(v, "length^3", [f"V = {g6(v)}"])


# ------------------------------------------------------------------------------------- geotechnical
@calc("soil_phase_relations", D, "Soil unit weights from index properties",
      "Total, dry and saturated unit weight, and water content from specific gravity, void ratio and saturation.",
      "gamma = (Gs + S e) gw / (1 + e); gamma_d = Gs gw / (1 + e); gamma_sat = (Gs + e) gw / (1 + e); w = S e / Gs",
      [I("gs", "num", "-", "specific gravity of solids"), I("e", "num", "-", "void ratio"), I("s", "num", "-", "degree of saturation 0..1", 1.0),
       I("gamma_w", "num", "kN/m3", "unit weight of water", 9.81)],
      "kN/m3", "soil mechanics phase relations", "converting lab data to unit weights", "", ("soil", "unit weight", "void ratio", "density", "saturation"))
def soil_phase_relations(gs: float, e: float, s: float, gamma_w: float) -> dict:
    positive(gs=gs, e=e, gamma_w=gamma_w)
    need(0 <= s <= 1, "s must be 0..1")
    g = (gs + s * e) * gamma_w / (1 + e)
    return R(g, "kN/m3", [f"gamma = {g6(g)}; dry = {g6(gs * gamma_w / (1 + e))}; saturated = {g6((gs + e) * gamma_w / (1 + e))}; w = {g6(s * e / gs)}"],
             gamma_dry=gs * gamma_w / (1 + e), gamma_sat=(gs + e) * gamma_w / (1 + e), water_content=s * e / gs)


@calc("effective_stress", D, "Vertical total, pore and effective stress at depth",
      "Stresses at a depth in a layered profile with a water table.",
      "sigma_v = sum(gamma_i h_i); u = gamma_w (z - z_w) below the water table; sigma' = sigma_v - u",
      [I("layers", "list", "[[thickness_m, unit_weight_kn_m3], ...]", "layers from the surface down (use saturated unit weight below the water table)"),
       I("depth", "num", "m", "depth of interest"), I("water_depth", "num", "m", "depth to the water table below the surface"),
       I("gamma_w", "num", "kN/m3", "unit weight of water", 9.81)],
      "kPa", "Terzaghi effective stress principle", "settlement and bearing inputs, shoring pressures", "layers must cover the depth", ("effective stress", "pore pressure", "total stress", "soil", "water table"))
def effective_stress(layers: list, depth: float, water_depth: float, gamma_w: float) -> dict:
    need(layers, "layers is empty")
    positive(depth=depth)
    nonneg(water_depth=water_depth)
    sigma, top = 0.0, 0.0
    for t, g in layers:
        t, g = float(t), float(g)
        use = min(t, max(depth - top, 0.0))
        sigma += use * g
        top += t
        if top >= depth:
            break
    need(top >= depth - 1e-9, "layers do not reach the requested depth")
    u = gamma_w * max(0.0, depth - water_depth)
    return R(sigma - u, "kPa", [f"sigma_v = {g6(sigma)}; u = {g6(u)}; sigma' = {g6(sigma - u)}"], total_kpa=sigma, pore_kpa=u)


@calc("consolidation_settlement", D, "Primary consolidation settlement of clay",
      "Final consolidation settlement of a compressible layer, normally or over-consolidated.",
      "NC: Sc = Cc H/(1+e0) log10((s0'+ds)/s0'); OC: Cr H/(1+e0) log10(pc/s0') + Cc H/(1+e0) log10((s0'+ds)/pc)",
      [I("cc", "num", "-", "compression index"), I("h", "num", "m", "layer thickness"), I("e0", "num", "-", "initial void ratio"),
       I("sigma0", "num", "kPa", "initial effective stress at mid-layer"), I("dsigma", "num", "kPa", "stress increase at mid-layer"),
       I("cr", "num", "-", "recompression index (over-consolidated clay)", 0.0), I("pc", "num", "kPa", "preconsolidation pressure (0 for normally consolidated)", 0.0)],
      "m", "Terzaghi one-dimensional consolidation", "foundation and fill settlement", "thick layers should be split into sublayers; immediate and secondary settlement are separate", ("settlement", "consolidation", "clay", "compressible", "terzaghi", "foundation"))
def consolidation_settlement(cc: float, h: float, e0: float, sigma0: float, dsigma: float, cr: float, pc: float) -> dict:
    positive(cc=cc, h=h, e0=e0, sigma0=sigma0, dsigma=dsigma)
    sf = sigma0 + dsigma
    if pc > sigma0 and cr > 0:
        if sf <= pc:
            s = cr * h / (1 + e0) * math.log10(sf / sigma0)
        else:
            s = cr * h / (1 + e0) * math.log10(pc / sigma0) + cc * h / (1 + e0) * math.log10(sf / pc)
    else:
        s = cc * h / (1 + e0) * math.log10(sf / sigma0)
    return R(s, "m", [f"Sc = {g6(s)} m = {g6(s * 1000)} mm"])


@calc("consolidation_time", D, "Time for a given degree of consolidation",
      "Time to reach a degree of consolidation.",
      "t = Tv Hdr^2 / cv; Tv = (pi/4) U^2 (U < 0.6), 1.781 - 0.933 log10(100 - U%) (U >= 0.6)",
      [I("u", "num", "-", "average degree of consolidation, 0..0.99"), I("h_dr", "num", "m", "longest drainage path"), I("cv", "num", "m2/year or m2/s", "coefficient of consolidation")],
      "same time unit as cv", "Terzaghi consolidation theory", "settlement timing and surcharge/wick drain checks", "Hdr = H for single drainage, H/2 for double", ("consolidation", "time", "settlement", "cv", "drainage path"))
def consolidation_time(u: float, h_dr: float, cv: float) -> dict:
    need(0 < u < 1, "u must be between 0 and 1")
    positive(h_dr=h_dr, cv=cv)
    tv = math.pi / 4 * u * u if u < 0.6 else 1.781 - 0.933 * math.log10(100 * (1 - u))
    t = tv * h_dr ** 2 / cv
    return R(t, "time unit of cv", [f"Tv = {g6(tv)}; t = {g6(t)}"], tv=tv)


@calc("immediate_settlement", D, "Elastic (immediate) footing settlement",
      "Immediate settlement of a footing on an elastic soil.",
      "Si = q B (1 - nu^2) Iw / E",
      [I("q", "num", "kPa", "net contact pressure"), I("b", "num", "m", "footing width"), I("nu", "num", "-", "Poisson's ratio"),
       I("e", "num", "kPa", "soil elastic modulus"), I("iw", "num", "-", "influence factor for the footing shape and point from the task's table")],
      "m", "elastic settlement theory", "short-term footing settlement", "choose E at the right strain level; layered soils need a layered method", ("settlement", "immediate", "elastic", "footing"))
def immediate_settlement(q: float, b: float, nu: float, e: float, iw: float) -> dict:
    positive(q=q, b=b, e=e, iw=iw)
    need(0 <= nu < 0.5, "nu must be 0..0.5")
    s = q * b * (1 - nu * nu) * iw / e
    return R(s, "m", [f"Si = {g6(s)} m = {g6(s * 1000)} mm"])


@calc("bearing_capacity", D, "Ultimate and allowable bearing capacity (Vesic)",
      "General bearing capacity equation with Vesic Nc, Nq, Ngamma and shape factors.",
      "qult = c Nc sc + q Nq sq + 0.5 g B Ng sg; Nq = e^(pi tan(phi)) tan^2(45 + phi/2); Nc = (Nq-1) cot(phi); Ng = 2 (Nq+1) tan(phi)",
      [I("c", "num", "kPa", "cohesion"), I("phi_deg", "num", "degrees", "friction angle"), I("gamma", "num", "kN/m3", "unit weight below the footing (buoyant if submerged)"),
       I("b", "num", "m", "footing width"), I("df", "num", "m", "embedment depth"), I("gamma_above", "num", "kN/m3", "unit weight above the footing base"),
       I("l", "num", "m", "footing length (0 or equal to b for a strip, treat as strip when 0)", 0.0), I("fs", "num", "-", "factor of safety", 3.0)],
      "kPa", "Vesic 1973; Terzaghi bearing capacity theory", "footing sizing and checks", "no depth, inclination or water-table-in-wedge factors: apply the task's method if it differs; "
      "use effective-stress values", ("bearing capacity", "footing", "foundation", "vesic", "terzaghi", "soil", "allowable"))
def bearing_capacity(c: float, phi_deg: float, gamma: float, b: float, df: float, gamma_above: float, l: float, fs: float) -> dict:
    nonneg(c=c, phi_deg=phi_deg, gamma=gamma, df=df, gamma_above=gamma_above)
    positive(b=b, fs=fs)
    phi = math.radians(phi_deg)
    nq = math.exp(math.pi * math.tan(phi)) * math.tan(math.pi / 4 + phi / 2) ** 2
    nc = 5.14 if phi_deg < 1e-6 else (nq - 1) / math.tan(phi)
    ng = 2 * (nq + 1) * math.tan(phi)
    bl = 0.0 if l <= 0 else b / l
    sc = 1 + bl * nq / nc
    sq = 1 + bl * math.tan(phi)
    sg = 1 - 0.4 * bl
    q = gamma_above * df
    qu = c * nc * sc + q * nq * sq + 0.5 * gamma * b * ng * sg
    return R(qu / fs, "kPa", [f"Nc = {g6(nc)}, Nq = {g6(nq)}, Ng = {g6(ng)}; qult = {g6(qu)} kPa", f"q_allowable = qult / {g6(fs)} = {g6(qu / fs)} kPa"],
             qult_kpa=qu, nc=nc, nq=nq, ngamma=ng)


@calc("rankine_earth_pressure", D, "Rankine active and passive earth pressure",
      "Coefficients and the resultant lateral force on a vertical wall with level backfill.",
      "Ka = tan^2(45 - phi/2); Kp = tan^2(45 + phi/2); Pa = 0.5 Ka g H^2 + Ka q H - 2 c sqrt(Ka) H (floor 0)",
      [I("phi_deg", "num", "degrees", "friction angle"), I("gamma", "num", "kN/m3", "unit weight"), I("h", "num", "m", "wall height"),
       I("surcharge", "num", "kPa", "uniform surcharge at the surface", 0.0), I("c", "num", "kPa", "cohesion", 0.0)],
      "kN/m", "Rankine theory", "retaining walls, basement walls, shoring", "smooth vertical wall, level backfill: Coulomb or the task's method for wall friction and sloping backfill; cohesion tension crack is not modelled", ("earth pressure", "rankine", "retaining wall", "active", "passive", "lateral", "ka"))
def rankine_earth_pressure(phi_deg: float, gamma: float, h: float, surcharge: float, c: float) -> dict:
    nonneg(phi_deg=phi_deg, c=c, surcharge=surcharge)
    positive(gamma=gamma, h=h)
    phi = math.radians(phi_deg)
    ka, kp = math.tan(math.pi / 4 - phi / 2) ** 2, math.tan(math.pi / 4 + phi / 2) ** 2
    tri, sur = 0.5 * ka * gamma * h * h, ka * surcharge * h
    pa = max(tri + sur - 2 * c * math.sqrt(ka) * h, 0.0)
    pp = 0.5 * kp * gamma * h * h
    arm = (tri * h / 3 + sur * h / 2) / (tri + sur) if (tri + sur) > 0 else h / 3
    return R(pa, "kN/m", [f"Ka = {g6(ka)}, Kp = {g6(kp)}; Pa = {g6(pa)} kN/m acting {g6(arm)} m above the base"], ka=ka, kp=kp, pp_kn_m=pp, arm_m=arm)


@calc("wall_stability", D, "Gravity or cantilever wall stability factors",
      "Sliding and overturning factors of safety, eccentricity and base pressures from resultants per metre of wall.",
      "FS_slide = (V tan(delta) + ca B + Pp) / H; FS_ot = M_R / M_O; e = B/2 - (M_R - M_O)/V; q = V/B (1 +/- 6e/B)",
      [I("v", "num", "kN/m", "sum of vertical forces (wall, soil on heel, no uplift)"), I("h", "num", "kN/m", "sum of horizontal driving forces"),
       I("m_resisting", "num", "kN m/m", "resisting moment about the toe"), I("m_overturning", "num", "kN m/m", "overturning moment about the toe"),
       I("b", "num", "m", "base width"), I("delta_deg", "num", "degrees", "base friction angle"),
       I("pp", "num", "kN/m", "passive resistance counted (often 0 or reduced)", 0.0), I("ca", "num", "kPa", "base adhesion", 0.0)],
      "-", "retaining wall design practice", "retaining wall and basement wall stability checks", "required factors of safety (commonly 1.5 sliding and 2.0 overturning) come from the task or code", ("retaining wall", "overturning", "sliding", "stability", "factor of safety", "eccentricity"))
def wall_stability(v: float, h: float, m_resisting: float, m_overturning: float, b: float, delta_deg: float, pp: float, ca: float) -> dict:
    positive(v=v, h=h, m_resisting=m_resisting, m_overturning=m_overturning, b=b)
    fs_s = (v * math.tan(math.radians(delta_deg)) + ca * b + pp) / h
    fs_o = m_resisting / m_overturning
    e = b / 2 - (m_resisting - m_overturning) / v
    warn = []
    if abs(e) > b / 6:
        warn.append(f"eccentricity {g6(e)} m exceeds B/6 = {g6(b / 6)} m")
    qmax = v / b * (1 + 6 * e / b) if abs(e) <= b / 6 else 2 * v / (3 * (b / 2 - e))
    return R(min(fs_s, fs_o), "-", [f"FS sliding = {g6(fs_s)}; FS overturning = {g6(fs_o)}; e = {g6(e)} m; q_max = {g6(qmax)} kPa"], warn,
             fs_sliding=fs_s, fs_overturning=fs_o, eccentricity_m=e, q_max_kpa=qmax)


@calc("peck_apparent_pressure_sand", D, "Braced cut apparent earth pressure in sand",
      "Rectangular apparent pressure envelope and strut load for a braced excavation in sand.",
      "p = 0.65 Ka gamma H; strut load = p H s (tributary, simple spans)",
      [I("phi_deg", "num", "degrees", "friction angle"), I("gamma", "num", "kN/m3", "unit weight"), I("h", "num", "m", "excavation depth"),
       I("strut_spacing", "num", "m", "horizontal strut spacing", 0.0)],
      "kPa", "Peck 1969 apparent pressure diagrams", "shoring and braced-cut checks in granular soil", "clay and layered soil diagrams differ; water pressure and surcharge are added separately; this is a screening check", ("shoring", "braced cut", "excavation", "peck", "strut", "apparent pressure"))
def peck_apparent_pressure_sand(phi_deg: float, gamma: float, h: float, strut_spacing: float) -> dict:
    positive(phi_deg=phi_deg, gamma=gamma, h=h)
    ka = math.tan(math.pi / 4 - math.radians(phi_deg) / 2) ** 2
    p = 0.65 * ka * gamma * h
    out = {"total_per_m_kn": p * h}
    if strut_spacing > 0:
        out["strut_load_kn"] = p * h * strut_spacing
    return R(p, "kPa", [f"Ka = {g6(ka)}; p = {g6(p)} kPa; total {g6(p * h)} kN/m"], **out)
