"""Machine design: combined stress, shafts, bolts, bearings, springs, fatigue, vibration.

Strengths, ratings, nut factors and endurance limits are inputs from the task's documents.
"""
from __future__ import annotations

import math

from ..core import I, R, calc, g6, need, nonneg, positive

D = "mechanical"


@calc("plane_stress", D, "Principal and von Mises stress (plane stress)",
      "Principal stresses, maximum shear and von Mises stress from sx, sy and txy, with optional yield safety factor.",
      "s1,2 = (sx+sy)/2 +/- sqrt(((sx-sy)/2)^2 + txy^2); svm = sqrt(sx^2 - sx sy + sy^2 + 3 txy^2); n = fy/svm",
      [I("sx", "num", "MPa", "normal stress x (tension positive)"), I("sy", "num", "MPa", "normal stress y"),
       I("txy", "num", "MPa", "shear stress"), I("fy", "num", "MPa", "yield strength, 0 to skip the safety factor", 0.0)],
      "MPa (von Mises)", "Mohr circle and distortion-energy theory (mechanics of materials)",
      "combined bending, axial and torsion at a point",
      "plane stress only; brittle materials need a different failure theory", ("von mises", "principal", "mohr", "combined stress"))
def plane_stress(sx: float, sy: float, txy: float, fy: float) -> dict:
    nonneg(fy=fy)
    c, r = (sx + sy) / 2, math.hypot((sx - sy) / 2, txy)
    s1, s2 = c + r, c - r
    vm = math.sqrt(sx * sx - sx * sy + sy * sy + 3 * txy * txy)
    tmax = (max(s1, s2, 0.0) - min(s1, s2, 0.0)) / 2
    return R(vm, "MPa", [f"s1 = {g6(s1)}; s2 = {g6(s2)}; absolute max shear = {g6(tmax)}; von Mises = {g6(vm)}"],
             s1=s1, s2=s2, tau_max=tmax, safety_factor=(fy / vm if fy and vm else None))


@calc("shaft_diameter", D, "Solid shaft diameter for bending plus torsion (static, distortion energy)",
      "Minimum solid round shaft diameter to keep von Mises stress at fy/n.",
      "d = (16 n sqrt(4 M^2 + 3 T^2) / (pi fy))^(1/3), M and T in N mm",
      [I("m", "num", "N m", "bending moment"), I("t", "num", "N m", "torque"), I("fy", "num", "MPa", "yield strength"),
       I("n", "num", "-", "required safety factor", lo=1.0, hi=10.0)],
      "mm", "Distortion-energy theory for a solid round shaft", "preliminary shaft sizing",
      "static yield only: no fatigue, stress concentration, keyway or deflection check", ("shaft", "torque", "torsion", "diameter"))
def shaft_diameter(m: float, t: float, fy: float, n: float) -> dict:
    nonneg(m=m, t=t)
    positive(fy=fy, n=n)
    d = (16 * n * math.sqrt(4 * (m * 1000) ** 2 + 3 * (t * 1000) ** 2) / (math.pi * fy)) ** (1 / 3)
    return R(d, "mm", [f"d = {g6(d)} mm; round up to a stock size"])


@calc("bolt_preload_torque", D, "Tightening torque for a bolt preload",
      "Torque needed to reach a target preload (a fraction of proof load).",
      "F = fraction x Sp x At; T = K F d",
      [I("d", "num", "mm", "nominal bolt diameter"), I("at", "num", "mm2", "tensile stress area"),
       I("sp", "num", "MPa", "proof strength"), I("fraction", "num", "-", "preload as a fraction of proof load", 0.75, lo=0.2, hi=1.0),
       I("k", "num", "-", "nut factor from the task or lubricant data", 0.2, lo=0.08, hi=0.4)],
      "N m", "Short-form torque equation T = K F d", "bolted joint assembly values",
      "torque control scatters preload widely; K depends strongly on lubrication", ("bolt", "torque", "preload", "tightening"))
def bolt_preload_torque(d: float, at: float, sp: float, fraction: float, k: float) -> dict:
    positive(d=d, at=at, sp=sp, fraction=fraction, k=k)
    f = fraction * sp * at
    t = k * f * d / 1000
    return R(t, "N m", [f"preload = {g6(f)} N; torque = {g6(t)} N m"], preload_n=f)


@calc("bearing_l10_life", D, "Rolling bearing basic rating life (L10)",
      "L10 life in hours from dynamic load rating, equivalent load and speed.",
      "L10 = (C/P)^p million rev (p = 3 ball, 10/3 roller); hours = L10 x 1e6 / (60 n)",
      [I("c", "num", "kN", "basic dynamic load rating"), I("p", "num", "kN", "equivalent dynamic load"),
       I("rpm", "num", "rev/min", "shaft speed"), I("kind", "str", "ball|roller", "bearing type", "ball")],
      "h", "ISO 281 basic rating life", "bearing selection and life checks",
      "basic life at 90 % reliability; no a1 / a_ISO modification factors", ("bearing", "l10", "life", "iso 281"))
def bearing_l10_life(c: float, p: float, rpm: float, kind: str) -> dict:
    positive(c=c, p=p, rpm=rpm)
    need(kind in ("ball", "roller"), "kind must be ball or roller")
    l10 = (c / p) ** (3.0 if kind == "ball" else 10.0 / 3.0)
    hours = l10 * 1e6 / (60 * rpm)
    return R(hours, "h", [f"L10 = {g6(l10)} million rev = {g6(hours)} h"], million_rev=l10)


@calc("helical_spring", D, "Helical compression spring rate and shear stress",
      "Spring rate, deflection and Wahl-corrected shear stress for a round-wire spring.",
      "k = G d^4 / (8 D^3 Na); C = D/d; Kw = (4C-1)/(4C-4) + 0.615/C; tau = Kw 8 F D / (pi d^3)",
      [I("d", "num", "mm", "wire diameter"), I("dm", "num", "mm", "mean coil diameter"), I("na", "num", "-", "active coils"),
       I("f", "num", "N", "axial force"), I("g", "num", "MPa", "shear modulus")],
      "N/mm (rate)", "Wahl (machine design)", "compression spring checks",
      "no buckling, surge or fatigue check", ("spring", "coil", "wahl", "stiffness"))
def helical_spring(d: float, dm: float, na: float, f: float, g: float) -> dict:
    positive(d=d, dm=dm, na=na, g=g)
    nonneg(f=f)
    idx = dm / d
    need(idx > 1.5, "spring index dm/d must exceed 1.5")
    rate = g * d ** 4 / (8 * dm ** 3 * na)
    kw = (4 * idx - 1) / (4 * idx - 4) + 0.615 / idx
    tau = kw * 8 * f * dm / (math.pi * d ** 3)
    warn = [] if 4 <= idx <= 12 else [f"spring index {idx:.3g} is outside the usual 4 to 12"]
    return R(rate, "N/mm", [f"C = {g6(idx)}; Kw = {g6(kw)}; tau = {g6(tau)} MPa; deflection = {g6(f / rate)} mm"],
             warnings=warn, shear_stress_mpa=tau, deflection_mm=f / rate, index=idx, wahl=kw)


@calc("goodman_fatigue", D, "Modified Goodman fatigue safety factor",
      "Fatigue and first-cycle yield safety factors from alternating and mean stress.",
      "1/n = sa/Se + sm/Sut; n_yield = Sy / (sa + sm)",
      [I("sa", "num", "MPa", "alternating stress (include stress concentration)"), I("sm", "num", "MPa", "mean stress, tension"),
       I("se", "num", "MPa", "corrected endurance limit"), I("sut", "num", "MPa", "ultimate strength"),
       I("sy", "num", "MPa", "yield strength")],
      "- (fatigue safety factor)", "Modified Goodman line with Langer yield check", "fluctuating loads",
      "compressive mean stress is not covered; Se must already carry the correction factors", ("fatigue", "goodman", "endurance"))
def goodman_fatigue(sa: float, sm: float, se: float, sut: float, sy: float) -> dict:
    nonneg(sa=sa, sm=sm)
    positive(se=se, sut=sut, sy=sy)
    need(sa + sm > 0, "sa and sm cannot both be zero")
    n = 1 / (sa / se + sm / sut)
    ny = sy / (sa + sm)
    return R(n, "-", [f"n_fatigue = {g6(n)}; n_yield = {g6(ny)}"], n_yield=ny, governing="fatigue" if n <= ny else "yield")


@calc("natural_frequency", D, "Natural frequency of a single-degree-of-freedom system",
      "Natural and damped frequency, with the frequency ratio and transmissibility for a forcing frequency.",
      "fn = sqrt(k/m)/(2 pi); fd = fn sqrt(1-z^2); r = f/fn; TR = sqrt((1+(2zr)^2) / ((1-r^2)^2 + (2zr)^2))",
      [I("k", "num", "N/m", "total stiffness"), I("m", "num", "kg", "mass"),
       I("zeta", "num", "-", "damping ratio", 0.0, lo=0.0, hi=1.0), I("f_force", "num", "Hz", "forcing frequency, 0 to skip", 0.0)],
      "Hz", "Single-degree-of-freedom vibration theory", "equipment isolation and resonance screening",
      "one mode only", ("vibration", "natural frequency", "resonance", "isolator", "transmissibility"))
def natural_frequency(k: float, m: float, zeta: float, f_force: float) -> dict:
    positive(k=k, m=m)
    nonneg(zeta=zeta, f_force=f_force)
    need(zeta < 1, "zeta must be below 1 (underdamped)")
    fn = math.sqrt(k / m) / (2 * math.pi)
    ratio = f_force / fn if f_force else None
    tr = None
    warn = []
    if ratio:
        den = math.hypot(1 - ratio ** 2, 2 * zeta * ratio)
        need(den > 0, "undamped resonance: response is unbounded")
        tr = math.hypot(1, 2 * zeta * ratio) / den
        if 0.8 <= ratio <= 1.2:
            warn.append("forcing frequency is within 20 % of resonance")
    return R(fn, "Hz", [f"fn = {g6(fn)} Hz"], warnings=warn, damped_hz=fn * math.sqrt(1 - zeta ** 2),
             ratio=ratio, transmissibility=tr)
