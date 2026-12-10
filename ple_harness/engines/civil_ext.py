"""Civil additions: roadway geometry, detention storage, stage-storage volume, channel shear stress.

Design speeds, friction factors, IDF coefficients and permissible stresses are inputs from the task's documents.
"""
from __future__ import annotations

import math

from .core import I, R, calc, g6, need, nonneg, positive

D = "civil"
G = 9.80665


@calc("stopping_sight_distance", D, "Stopping sight distance",
      "Reaction distance plus braking distance on a grade.",
      "SI: SSD = 0.278 V t + V^2 / (254 (a/9.81 + G)); US: SSD = 1.47 V t + V^2 / (30 (a/32.2 + G))",
      [I("v", "num", "km/h or mph", "design speed"), I("t_react", "num", "s", "perception-reaction time", 2.5),
       I("decel", "num", "m/s2 or ft/s2", "deceleration rate; 0 = AASHTO default (3.4 m/s2 or 11.2 ft/s2)", 0.0),
       I("grade", "num", "m/m", "grade as a fraction, + uphill, - downhill", 0.0, lo=-0.15, hi=0.15),
       I("units", "str", "si|ip", "unit system", "si")],
      "m or ft", "AASHTO Green Book equation 3-2", "sight-distance checks for crest curves, intersections and driveways",
      "use the task's design speed, reaction time and deceleration; downhill grades lengthen the distance",
      ("stopping sight distance", "ssd", "sight distance", "road", "aashto", "braking"))
def stopping_sight_distance(v: float, t_react: float, decel: float, grade: float, units: str) -> dict:
    positive(v=v)
    nonneg(t_react=t_react)
    need(units in ("si", "ip"), "units must be si or ip")
    if units == "si":
        a = decel if decel > 0 else 3.4
        denom = 254 * (a / 9.81 + grade)
        need(denom > 0, "grade too steep downhill for the deceleration")
        d_r, d_b, u = 0.278 * v * t_react, v * v / denom, "m"
    else:
        a = decel if decel > 0 else 11.2
        denom = 30 * (a / 32.2 + grade)
        need(denom > 0, "grade too steep downhill for the deceleration")
        d_r, d_b, u = 1.47 * v * t_react, v * v / denom, "ft"
    return R(d_r + d_b, u, [f"reaction = {g6(d_r)}; braking = {g6(d_b)} (a = {g6(a)})"], reaction=d_r, braking=d_b)


@calc("vertical_curve", D, "Parabolic vertical curve elevation, K value and turning point",
      "Elevation at a distance from the PVC, the K value, and the high or low point.",
      "y(x) = y_PVC + g1 x + (g2 - g1) x^2 / (2 L) (grades as fractions); K = L / |A| (A in percent); x_turn = -g1 L / (g2 - g1)",
      [I("g1_pct", "num", "%", "entering grade in percent (signed)", lo=-30, hi=30), I("g2_pct", "num", "%", "exiting grade in percent (signed)", lo=-30, hi=30),
       I("length", "num", "m or ft", "curve length L measured horizontally"), I("x", "num", "m or ft", "distance from the PVC (0..L)"),
       I("y_pvc", "num", "m or ft", "elevation at the PVC")],
      "m or ft (elevation at x)", "parabolic vertical curve geometry", "grading and profile design, drainage low points, K-value checks",
      "stations and elevations must use one length unit; the required K for the design speed comes from the task",
      ("vertical curve", "k value", "profile", "crest", "sag", "pvc", "grade", "low point"))
def vertical_curve(g1_pct: float, g2_pct: float, length: float, x: float, y_pvc: float) -> dict:
    positive(length=length)
    need(0 <= x <= length, "x must lie between 0 and the curve length")
    a = g2_pct - g1_pct
    g1, g2 = g1_pct / 100.0, g2_pct / 100.0
    y = y_pvc + g1 * x + (g2 - g1) * x * x / (2 * length)
    out: dict = dict(a_pct=a, curve_type="crest" if a < 0 else ("sag" if a > 0 else "tangent"))
    if a != 0:
        out["k"] = length / abs(a)
        xt = -g1 * length / (g2 - g1)
        if 0 < xt < length:
            out["x_turn"] = xt
            out["y_turn"] = y_pvc + g1 * xt + (g2 - g1) * xt * xt / (2 * length)
    out["y_pvt"] = y_pvc + g1 * length + (g2 - g1) * length / 2
    return R(y, "m or ft", [f"A = {g6(a)} %; y({g6(x)}) = {g6(y)}"], **out)


@calc("horizontal_curve", D, "Simple circular curve elements",
      "Tangent, arc length, long chord, external and middle ordinate from radius and deflection angle.",
      "T = R tan(D/2); L = R D (rad); LC = 2 R sin(D/2); E = R (sec(D/2) - 1); M = R (1 - cos(D/2))",
      [I("radius", "num", "m or ft", "curve radius"), I("delta_deg", "num", "deg", "deflection angle D", lo=0, hi=180)],
      "m or ft (arc length)", "circular curve geometry", "road, ramp and site-layout curves",
      "arc definition only; chord definition of degree of curve is not used here",
      ("horizontal curve", "radius", "tangent", "arc length", "chord", "curve elements", "deflection angle"))
def horizontal_curve(radius: float, delta_deg: float) -> dict:
    positive(radius=radius, delta_deg=delta_deg)
    need(delta_deg < 180, "delta_deg must be below 180")
    dr = math.radians(delta_deg)
    t = radius * math.tan(dr / 2)
    arc = radius * dr
    lc = 2 * radius * math.sin(dr / 2)
    e = radius * (1 / math.cos(dr / 2) - 1)
    m = radius * (1 - math.cos(dr / 2))
    return R(arc, "m or ft", [f"T = {g6(t)}; L = {g6(arc)}; LC = {g6(lc)}; E = {g6(e)}; M = {g6(m)}"],
             tangent=t, long_chord=lc, external=e, middle_ordinate=m)


@calc("min_curve_radius", D, "Minimum horizontal curve radius from superelevation and friction",
      "Smallest radius for a design speed given superelevation and side friction.",
      "SI: R = V^2 / (127 (e + f)); US: R = V^2 / (15 (e + f))",
      [I("v", "num", "km/h or mph", "design speed"), I("e", "num", "m/m", "superelevation rate as a fraction", lo=0, hi=0.12),
       I("f", "num", "-", "side-friction factor from the task's table", lo=0, hi=0.4), I("units", "str", "si|ip", "unit system", "si")],
      "m or ft", "AASHTO Green Book equation 3-8", "curve design and checks",
      "e and f come from the task's design table for the speed; the result is a minimum",
      ("curve radius", "superelevation", "side friction", "design speed", "minimum radius"))
def min_curve_radius(v: float, e: float, f: float, units: str) -> dict:
    positive(v=v)
    nonneg(e=e, f=f)
    need(e + f > 0, "e + f must be > 0")
    need(units in ("si", "ip"), "units must be si or ip")
    r = v * v / ((127 if units == "si" else 15) * (e + f))
    return R(r, "m" if units == "si" else "ft", [f"R = {g6(v)}^2 / (k (e + f)) = {g6(r)}"])


@calc("detention_storage_rational", D, "Detention volume by the modified rational method",
      "Storage needed so that a pond with a fixed allowable outflow absorbs the worst-duration storm.",
      "for each duration t: V(t) = (C i(t) A - Q_out) t, i(t) = a / (t + b)^c; V = max over t",
      [I("c", "num", "-", "runoff coefficient (post-development)", lo=0, hi=1.0), I("area", "num", "ha or acres", "catchment area"),
       I("a", "num", "-", "IDF coefficient a (as idf_intensity)"), I("b", "num", "min", "IDF coefficient b"), I("c_exp", "num", "-", "IDF exponent c"),
       I("q_out", "num", "m3/s or cfs", "allowable (constant) outflow, e.g. pre-development peak"),
       I("t_max_min", "num", "min", "longest duration to test", 1440.0, lo=10, hi=10080), I("units", "str", "si|ip", "unit system", "si")],
      "m3 or ft3", "modified rational method (storage envelope)", "preliminary pond sizing against a pre-development release rate",
      "assumes a constant outflow equal to the allowable rate, which overestimates storage versus routing a hydrograph; use the method "
      "the task names (SCS hydrograph, routing) when it differs; IDF coefficients must give mm/h (si) or in/h (ip)",
      ("detention", "pond", "storage volume", "modified rational", "stormwater", "outflow", "retention"))
def detention_storage_rational(c: float, area: float, a: float, b: float, c_exp: float, q_out: float,
                               t_max_min: float, units: str) -> dict:
    positive(c=c, area=area, a=a, c_exp=c_exp)
    nonneg(b=b, q_out=q_out)
    need(c <= 1, "c must be <= 1")
    need(units in ("si", "ip"), "units must be si or ip")
    k = 1 / 360.0 if units == "si" else 1.0
    best_v, best_t = 0.0, 0
    for t in range(1, int(t_max_min) + 1):
        i = a / (t + b) ** c_exp
        v = (c * i * area * k - q_out) * t * 60.0
        if v > best_v:
            best_v, best_t = v, t
    peak_in = c * (a / (1 + b) ** c_exp) * area * k
    warn = ["the allowable outflow exceeds the inflow at every duration tested: no storage needed"] if best_v == 0 else []
    if best_t == int(t_max_min):
        warn.append("the critical duration is the longest tested: raise t_max_min")
    return R(best_v, "m3" if units == "si" else "ft3", [f"critical duration = {best_t} min; V = {g6(best_v)}"], warnings=warn,
             critical_duration_min=best_t, inflow_at_1min=peak_in)


@calc("stage_storage_volume", D, "Pond volume below an elevation from stage-area data",
      "Cumulative volume up to a target elevation from a table of [elevation, surface area].",
      "frustum layers: V = h (A1 + A2 + sqrt(A1 A2)) / 3 (area linear in elevation within a layer); or average end area: V = h (A1 + A2) / 2",
      [I("points", "list", "[[elevation, area], ...]", "contour table, ascending elevation, areas in length^2"),
       I("target_elev", "num", "length", "elevation up to which to compute volume (within the table)"),
       I("method", "str", "frustum|average", "layer volume formula", "frustum")],
      "length^3", "prismoidal / average-end-area volume", "stormwater pond rating, storage at overflow elevation, cut volume between contours",
      "areas must be at the listed elevations in the same length unit; the task may require a specific method",
      ("stage storage", "pond volume", "contour", "storage", "detention volume", "average end area", "frustum"))
def stage_storage_volume(points: list, target_elev: float, method: str) -> dict:
    need(len(points) >= 2 and all(len(p) == 2 for p in points), "points must be at least two [elevation, area] pairs")
    pts = [(float(p[0]), float(p[1])) for p in points]
    need(all(pts[k][0] < pts[k + 1][0] for k in range(len(pts) - 1)), "elevations must be strictly ascending")
    need(all(p[1] >= 0 for p in pts), "areas must be >= 0")
    need(method in ("frustum", "average"), "method must be frustum or average")
    need(pts[0][0] <= target_elev <= pts[-1][0], "target_elev outside the table")

    def layer(h: float, a1: float, a2: float) -> float:
        return h * (a1 + a2 + math.sqrt(a1 * a2)) / 3 if method == "frustum" else h * (a1 + a2) / 2

    total, table = 0.0, [(pts[0][0], 0.0)]
    for (z1, a1), (z2, a2) in zip(pts, pts[1:]):
        if target_elev <= z1:
            break
        top = min(z2, target_elev)
        a_top = a1 + (a2 - a1) * (top - z1) / (z2 - z1)
        total += layer(top - z1, a1, a_top)
        table.append((top, total))
    return R(total, "length^3", [f"V({g6(target_elev)}) = {g6(total)}"], table=[[z, v] for z, v in table])


@calc("channel_shear_stress", D, "Boundary shear stress in an open channel",
      "Average and maximum bed shear for checking lining or riprap permissible shear.",
      "tau_avg = gamma R S; tau_max,bed = gamma y S; gamma = 9810 N/m3 (SI) or 62.4 lb/ft3 (US)",
      [I("hydraulic_radius", "num", "m or ft", "hydraulic radius A/P"), I("slope", "num", "m/m", "energy or bed slope"),
       I("depth", "num", "m or ft", "flow depth (0 = skip the maximum)", 0.0), I("units", "str", "si|ip", "unit system", "si")],
      "Pa or psf", "tractive force method (HEC-15)", "channel lining and riprap checks against permissible shear",
      "bend and side-slope correction factors, and the permissible shear of the lining, come from the task or HEC-15",
      ("shear stress", "tractive force", "channel lining", "riprap", "erosion", "permissible shear"))
def channel_shear_stress(hydraulic_radius: float, slope: float, depth: float, units: str) -> dict:
    positive(hydraulic_radius=hydraulic_radius, slope=slope)
    nonneg(depth=depth)
    need(units in ("si", "ip"), "units must be si or ip")
    gamma = 9810.0 if units == "si" else 62.4
    tau = gamma * hydraulic_radius * slope
    out = {"tau_max_bed": gamma * depth * slope} if depth > 0 else {}
    return R(tau, "Pa" if units == "si" else "psf", [f"tau = {g6(gamma)} x {g6(hydraulic_radius)} x {g6(slope)} = {g6(tau)}"], **out)
