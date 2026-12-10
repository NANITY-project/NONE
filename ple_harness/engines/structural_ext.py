"""Structural additions: roof snow drift, steel column strength, RC column axial limit, steel-deck diaphragm deflection.

Material strengths, section properties, ground snow loads, deck stiffness (G') and code factors are inputs from the task's documents.
"""
from __future__ import annotations

import math

from .core import I, R, calc, g6, need, nonneg, positive

D = "structural"
FT_PER_M = 3.280839895
PSF_PER_KPA = 20.88543
KN_M3_PER_PCF = 0.157087


@calc("snow_drift", D, "Roof snow drift surcharge at a step or parapet (ASCE 7 form)",
      "Drift height, width and peak surcharge load at a roof step, leeward or windward.",
      "US: gamma = 0.13 pg + 14 (<= 30 pcf); hd = 0.43 lu^(1/3) (pg + 10)^(1/4) - 1.5 (ft, psf; x 0.75 windward); "
      "SI: the same equations after converting pg to psf and lu to ft, results converted back (gamma in kN/m3, hd in m); "
      "hb = ps / gamma; hc = h_step - hb; if hd <= hc: w = 4 hd; else w = 4 hd^2 / hc (<= 8 hc), height = hc; peak = gamma x height",
      [I("pg", "num", "psf or kPa", "ground snow load"), I("lu", "num", "ft or m", "upwind fetch length of the roof that supplies the drift"),
       I("ps", "num", "psf or kPa", "balanced (flat-roof) snow load on the lower roof"),
       I("h_step", "num", "ft or m", "height of the step or parapet above the lower roof"),
       I("units", "str", "ip|si", "unit system", "ip"), I("mode", "str", "leeward|windward", "which drift formula (windward = 0.75 of the leeward result)", "leeward"),
       I("is_factor", "num", "-", "importance factor Is; hd is multiplied by sqrt(Is) as in the FEMA P-957 form. Leave 1.0 if the task's edition does not", 1.0, lo=0.8, hi=1.3)],
      "psf or kPa (peak drift surcharge)", "ASCE 7 section 7.7 drift equations (US form confirmed against FEMA P-957 and SkyCiv's ASCE 7-10 notes); check the task's edition",
      "rooftop equipment, parapets and adjacent higher roofs",
      "drift is required only if hc/hb >= 0.2 (reported as a flag); the formula is edition specific (7-10, 7-16 and 7-22 differ in details) "
      "so use the task's own formula if it gives one; for the windward case lu is the LOWER roof's fetch; sliding and rain-on-snow surcharges are separate",
      ("snow drift", "drift", "snow load", "parapet", "roof step", "asce 7", "surcharge", "leeward"))
def snow_drift(pg: float, lu: float, ps: float, h_step: float, units: str, mode: str, is_factor: float) -> dict:
    positive(pg=pg, lu=lu, ps=ps, h_step=h_step, is_factor=is_factor)
    need(units in ("ip", "si"), "units must be ip or si")
    need(mode in ("leeward", "windward"), "mode must be leeward or windward")
    if units == "ip":
        gamma = min(0.13 * pg + 14.0, 30.0)
        hd = 0.43 * lu ** (1 / 3) * (pg + 10.0) ** 0.25 - 1.5
        ul, uh = "psf", "ft"
    else:   # exact conversion of the US equations: no separately remembered SI constants to get wrong
        pg_psf, lu_ft = pg * PSF_PER_KPA, lu * FT_PER_M
        gamma = min(0.13 * pg_psf + 14.0, 30.0) * KN_M3_PER_PCF
        hd = (0.43 * lu_ft ** (1 / 3) * (pg_psf + 10.0) ** 0.25 - 1.5) / FT_PER_M
        ul, uh = "kPa", "m"
    if mode == "windward":
        hd *= 0.75
    hd *= math.sqrt(is_factor)
    warn = []
    if hd <= 0:
        warn.append("the drift formula gives no drift for this fetch length")
        hd = 0.0
    hb = ps / gamma
    hc = h_step - hb
    need(hc > 0, "the balanced snow is already as deep as the step: no drift can form")
    required = hc / hb >= 0.2
    if hd <= hc:
        height, width = hd, 4 * hd
    else:
        height, width = hc, min(4 * hd * hd / hc, 8 * hc)
    peak = gamma * height
    return R(peak, ul, [f"gamma = {g6(gamma)}; hd = {g6(hd)} {uh}; hb = {g6(hb)}; hc = {g6(hc)}; drift height = {g6(height)}; width = {g6(width)}"],
             warnings=warn, gamma=gamma, hd=hd, drift_height=height, drift_width=width, hb=hb, hc=hc, drift_required=required)


@calc("steel_compression_aisc", D, "Steel column flexural-buckling strength (AISC 360 chapter E3)",
      "Design (LRFD) and allowable (ASD) axial compressive strength from slenderness.",
      "Fe = pi^2 E / (KL/r)^2; KL/r <= 4.71 sqrt(E/Fy): Fcr = 0.658^(Fy/Fe) Fy; else Fcr = 0.877 Fe; Pn = Fcr Ag; "
      "LRFD phi = 0.90; ASD Omega = 1.67",
      [I("fy", "num", "MPa", "yield stress"), I("kl", "num", "mm", "effective length K L about the governing axis"),
       I("r", "num", "mm", "radius of gyration about that axis"), I("ag", "num", "mm2", "gross area"),
       I("e", "num", "MPa", "modulus of elasticity", 200000.0), I("phi", "num", "-", "LRFD resistance factor", 0.90, lo=0.5, hi=1.0),
       I("omega", "num", "-", "ASD safety factor", 1.67, lo=1.0, hi=3.0)],
      "kN (phi Pn)", "AISC 360-16 sections E3 and E1", "column, strut and brace compression checks (nonslender sections)",
      "slender elements (chapter E7), torsional and flexural-torsional buckling, and built-up members need separate checks; "
      "KL/r above 200 is flagged; use the governing axis",
      ("column", "compression", "buckling", "aisc", "kl/r", "slenderness", "axial capacity", "brace"))
def steel_compression_aisc(fy: float, kl: float, r: float, ag: float, e: float, phi: float, omega: float) -> dict:
    positive(fy=fy, kl=kl, r=r, ag=ag, e=e)
    sl = kl / r
    fe = math.pi ** 2 * e / sl ** 2
    limit = 4.71 * math.sqrt(e / fy)
    fcr = 0.658 ** (fy / fe) * fy if sl <= limit else 0.877 * fe
    pn = fcr * ag / 1000.0
    warn = ["KL/r > 200: beyond the recommended slenderness limit"] if sl > 200 else []
    return R(phi * pn, "kN", [f"KL/r = {g6(sl)}; Fe = {g6(fe)}; Fcr = {g6(fcr)} MPa; Pn = {g6(pn)} kN"], warnings=warn,
             pn_kn=pn, allowable_kn=pn / omega, slenderness=sl, fe_mpa=fe, fcr_mpa=fcr, inelastic=sl <= limit)


@calc("rc_column_axial_max", D, "Reinforced-concrete column maximum axial strength (ACI 318)",
      "Concentric axial strength limit phi Pn,max for a tied or spiral column.",
      "Po = 0.85 fc' (Ag - Ast) + fy Ast; Pn,max = 0.80 Po (tied) or 0.85 Po (spiral); phi = 0.65 (tied) or 0.75 (spiral)",
      [I("fc", "num", "MPa", "concrete compressive strength fc'"), I("fy", "num", "MPa", "rebar yield strength"),
       I("ag", "num", "mm2", "gross section area"), I("ast", "num", "mm2", "longitudinal steel area"),
       I("kind", "str", "tied|spiral", "transverse reinforcement type", "tied")],
      "kN (phi Pn,max)", "ACI 318-19 sections 22.4.2 and 21.2.2", "column axial capacity checks",
      "no moment: combined axial and bending needs an interaction diagram; ACI 318 edition factors come from the task",
      ("rc column", "concrete column", "axial capacity", "aci 318", "tied column", "spiral"))
def rc_column_axial_max(fc: float, fy: float, ag: float, ast: float, kind: str) -> dict:
    positive(fc=fc, fy=fy, ag=ag)
    nonneg(ast=ast)
    need(ast < ag, "ast must be smaller than ag")
    need(kind in ("tied", "spiral"), "kind must be tied or spiral")
    po = (0.85 * fc * (ag - ast) + fy * ast) / 1000.0
    k, phi = (0.80, 0.65) if kind == "tied" else (0.85, 0.75)
    rho = ast / ag
    warn = [] if 0.01 <= rho <= 0.08 else [f"steel ratio {g6(rho)} is outside the usual 1 to 8 percent limits"]
    return R(phi * k * po, "kN", [f"Po = {g6(po)} kN; Pn,max = {g6(k * po)} kN; phi = {phi}"], warnings=warn,
             po_kn=po, pn_max_kn=k * po, steel_ratio=rho)


@calc("diaphragm_deflection", D, "Midspan deflection of a flexible deck diaphragm (bending plus shear)",
      "Flexural deflection from chord axial strain plus shear deflection from the deck's effective shear stiffness G'.",
      "delta_b = 5 w L^4 / (192 E A_chord b^2); delta_s = w L^2 / (8 G' b); total = delta_b + delta_s",
      [I("w", "num", "force/length", "uniform lateral line load"), I("span_l", "num", "length", "diaphragm span between supports"),
       I("depth_b", "num", "length", "diaphragm depth perpendicular to the span (chord to chord)"),
       I("e", "num", "force/length^2", "chord modulus of elasticity"), I("a_chord", "num", "length^2", "area of ONE chord"),
       I("g_prime", "num", "force/length", "effective shear stiffness G' of the deck (e.g. kip/in)")],
      "length", "deep-beam analogy for deck diaphragms (SDI Diaphragm Design Manual)", "roof-deck lateral drift and diaphragm flexibility checks",
      "use ONE consistent unit set (e.g. kip, in); chord splice slip, fastener slip beyond what G' includes, and openings add deflection; "
      "G' must be the value the task or deck catalogue gives for the deck and fastening pattern, reduced as the task says",
      ("diaphragm deflection", "deck", "g prime", "shear stiffness", "flexible diaphragm", "roof deck", "drift"))
def diaphragm_deflection(w: float, span_l: float, depth_b: float, e: float, a_chord: float, g_prime: float) -> dict:
    positive(w=w, span_l=span_l, depth_b=depth_b, e=e, a_chord=a_chord, g_prime=g_prime)
    db = 5 * w * span_l ** 4 / (192 * e * a_chord * depth_b ** 2)
    ds = w * span_l ** 2 / (8 * g_prime * depth_b)
    warn = ["span/depth above 4: check the code's aspect-ratio limit for the deck"] if span_l / depth_b > 4 else []
    return R(db + ds, "length", [f"bending = {g6(db)}; shear = {g6(ds)}; total = {g6(db + ds)}"], warnings=warn,
             bending=db, shear=ds, aspect_ratio=span_l / depth_b)
