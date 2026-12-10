"""Structural formulas. Strengths, factors and section properties are inputs from the task's documents."""
import math

from ..core import need
from ._spec import A, L, P, Z, formula

D = "structural"


def _composite(rects):
    need(bool(rects), "need at least one rectangle")
    parts = [(float(b), float(h), float(y)) for b, h, y in rects]
    need(all(b > 0 and h > 0 for b, h, _ in parts), "b and h must be positive")
    area = sum(b * h for b, h, _ in parts)
    yb = sum(b * h * (y + h / 2) for b, h, y in parts) / area
    i = sum(b * h ** 3 / 12 + b * h * (y + h / 2 - yb) ** 2 for b, h, y in parts)
    bot, top = min(y for _, _, y in parts), max(y + h for _, h, y in parts)
    return i, {"area": area, "ybar": yb, "s_top": i / (top - yb), "s_bottom": i / (yb - bot)}


formula("composite_section", D, "Built-up section made of rectangles (parallel axis)", "I = sum(b h^3/12 + A d^2)",
        [L("rects", "[b, h, y_bottom]", "rectangles stacked or side by side")], "length^4", "Parallel axis theorem",
        "built up, centroid, moment of inertia, tee, plate girder", _composite,
        ("T section: 100x20 flange on a 20x100 web", {"rects": [[20, 100, 0], [100, 20, 100]]}, 5333333.33,
         "ybar = (2000x50 + 2000x110)/4000 = 80; I = 20x100^3/12 + 2000x30^2 + 100x20^3/12 + 2000x30^2"))


def _h1(pr, pc, mrx, mcx, mry, mcy):
    p, m = pr / pc, mrx / mcx + mry / mcy
    ratio = p + 8 / 9 * m if p >= 0.2 else p / 2 + m
    return ratio, {"passes": ratio <= 1.0, "equation": "H1-1a" if p >= 0.2 else "H1-1b"}


formula("beam_column_interaction", D, "Steel beam-column interaction (AISC H1-1)",
        "Pr/Pc >= 0.2: Pr/Pc + 8/9 (Mrx/Mcx + Mry/Mcy); else Pr/2Pc + (Mrx/Mcx + Mry/Mcy)",
        [Z("pr", "kN", "required axial"), P("pc", "kN", "available axial"), Z("mrx", "kN m", "required major moment"),
         P("mcx", "kN m", "available major moment"), Z("mry", "kN m", "required minor moment", 0.0),
         P("mcy", "kN m", "available minor moment", 1.0)], "- (ratio)", "AISC 360 section H1",
        "interaction, combined axial bending, beam column", _h1,
        ("Pr/Pc = 0.4, Mrx/Mcx = 0.45", {"pr": 400, "pc": 1000, "mrx": 90, "mcx": 200}, 0.8, "0.4 + 8/9 x 0.45"))
formula("steel_block_shear", D, "Block shear rupture (AISC J4.3)",
        "Rn = min(0.6 Fu Anv + Ubs Fu Ant, 0.6 Fy Agv + Ubs Fu Ant)",
        [P("fy", "MPa", "yield"), P("fu", "MPa", "ultimate"), P("agv", "mm2", "gross shear area"), P("anv", "mm2", "net shear area"),
         P("ant", "mm2", "net tension area"), P("ubs", "-", "1.0 uniform, 0.5 non-uniform", 1.0)], "kN (nominal)", "AISC 360 J4.3",
        "block shear, connection, gusset",
        lambda fy, fu, agv, anv, ant, ubs: (min(0.6 * fu * anv, 0.6 * fy * agv) + ubs * fu * ant) / 1000,
        ("A36 plate", {"fy": 250, "fu": 400, "agv": 2000, "anv": 1500, "ant": 500}, 500.0, "min(360, 300) + 200 kN"))
formula("bolt_bearing_tearout", D, "Bolt bearing and tearout (AISC J3, deformation considered)",
        "Rn = min(1.2 lc t Fu, 2.4 d t Fu)",
        [P("lc", "mm", "clear distance in the load direction"), P("t", "mm", "plate thickness"), P("d", "mm", "bolt diameter"),
         P("fu", "MPa", "plate ultimate")], "kN (nominal per bolt)", "AISC 360 J3", "bearing, tearout, bolt hole",
        lambda lc, t, d, fu: min(1.2 * lc * t * fu, 2.4 * d * t * fu) / 1000,
        ("M20 in a 10 mm plate", {"lc": 30, "t": 10, "d": 20, "fu": 400}, 144.0, "min(1.2x30x10x400, 2.4x20x10x400)"))


def _bolt_group(bolts, px, py, x, y):
    need(len(bolts) >= 2, "need at least two bolts")
    n = len(bolts)
    cx, cy = sum(b[0] for b in bolts) / n, sum(b[1] for b in bolts) / n
    j = sum((b[0] - cx) ** 2 + (b[1] - cy) ** 2 for b in bolts)
    m = (x - cx) * py - (y - cy) * px
    f = [math.hypot(px / n - m * (b[1] - cy) / j, py / n + m * (b[0] - cx) / j) for b in bolts]
    return max(f), {"bolt_forces": f, "moment": m, "centroid": [cx, cy]}


formula("eccentric_bolt_group", D, "Eccentrically loaded bolt group (elastic method, in-plane)",
        "F_i = P/n + M r_i / sum r^2",
        [L("bolts", "[x, y]", "bolt coordinates"), A("px", "force", "load x"), A("py", "force", "load y"),
         A("x", "length", "load point x"), A("y", "length", "load point y")], "force (most loaded bolt)", "Elastic vector method",
        "eccentric, bolt group, connection", _bolt_group,
        ("two bolts 100 apart, 10 down at x = 100", {"bolts": [[0, 0], [0, 100]], "px": 0, "py": -10, "x": 100, "y": 50},
         11.1803399, "M = 1000, J = 5000, torsion 10 horizontal, direct 5 vertical"))


def _punching(vu, fc, bx, cy, d, alpha_s, lam, phi):
    bo = 2 * (bx + d) + 2 * (cy + d)
    beta = max(bx, cy) / min(bx, cy)
    size = min(1.0, math.sqrt(2 / (1 + 0.004 * d)))
    vc = min(0.33, 0.17 * (1 + 2 / beta), 0.083 * (2 + alpha_s * d / bo)) * size * lam * math.sqrt(fc)
    cap = phi * vc * bo * d / 1000
    return vu / cap, {"phi_vc_kn": cap, "bo_mm": bo, "size_factor": size, "passes": vu <= cap}


formula("rc_punching_shear", D, "Two-way (punching) shear, interior column (ACI 318-19 SI form)",
        "vc = min(0.33, 0.17(1+2/beta), 0.083(2+as d/bo)) lambda_s sqrt(f'c); bo at d/2",
        [Z("vu", "kN", "factored shear"), P("fc", "MPa", "concrete strength"), P("bx", "mm", "column side x"),
         P("cy", "mm", "column side y"), P("d", "mm", "effective depth"), P("alpha_s", "-", "40 interior", 40.0),
         P("lam", "-", "lightweight factor", 1.0), P("phi", "-", "strength factor", 0.75)], "- (demand/capacity)",
        "ACI 318-19 22.6", "punching, flat slab, two way shear, footing", _punching,
        ("400 column, d 200, f'c 25", {"vu": 297, "fc": 25, "bx": 400, "cy": 400, "d": 200}, 0.5,
         "bo = 2400; vc = 1.65 MPa; phi Vc = 0.75x1.65x2400x200 = 594 kN"), "no unbalanced moment transfer")


def _ie(ig, icr, mcr, ma):
    ie = ig if ma <= (2 / 3) * mcr else icr / (1 - ((2 / 3) * mcr / ma) ** 2 * (1 - icr / ig))
    return min(ie, ig)


formula("rc_effective_inertia", D, "Effective second moment of area of cracked concrete (ACI 318-19)",
        "Ma <= 2/3 Mcr: Ie = Ig; else Ie = Icr / (1 - (2Mcr/3Ma)^2 (1 - Icr/Ig))",
        [P("ig", "mm4", "gross"), P("icr", "mm4", "cracked"), P("mcr", "kN m", "cracking moment"), P("ma", "kN m", "service moment")],
        "mm4", "ACI 318-19 24.2.3.5", "deflection, cracked, effective inertia", _ie,
        ("Ma = 4/3 Mcr, Icr = Ig/2", {"ig": 1000, "icr": 500, "mcr": 60, "ma": 80}, 571.428571, "500/(1 - 0.25x0.5)"))
formula("deflection_limit", D, "Deflection against a span/ratio limit", "limit = L / n; utilisation = delta / limit",
        [Z("delta", "mm", "calculated deflection"), P("span", "mm", "span"), P("n", "-", "limit denominator, e.g. 360")],
        "- (ratio)", "Serviceability convention", "serviceability, l/360, l/240",
        lambda delta, span, n: (delta / (span / n), {"limit_mm": span / n, "passes": delta <= span / n}),
        ("12 mm on 6 m at L/360", {"delta": 12, "span": 6000, "n": 360}, 0.72, "12 / 16.667"))
formula("torsion_circular", D, "Torsion of a solid or hollow round shaft", "tau = T r / J; theta = T L / (G J)",
        [P("t", "N m", "torque"), P("do", "mm", "outer diameter"), Z("di", "mm", "inner diameter", 0.0),
         P("length", "mm", "length", 1000.0), P("g", "MPa", "shear modulus", 77000.0)], "MPa", "Mechanics of materials",
        "torsion, twist, shaft", lambda t, do, di, length, g: (
            t * 1000 * do / 2 / (math.pi * (do ** 4 - di ** 4) / 32),
            {"twist_rad": t * 1000 * length / (g * math.pi * (do ** 4 - di ** 4) / 32)}),
        ("100 N m on 20 mm bar", {"t": 100, "do": 20}, 63.661977, "16 T / (pi d^3) = 1.6e6 / 25132.7"))
formula("adjusted_design_value", D, "Reference value times adjustment factors (wood, bearing and similar)", "F' = F x product(C_i)",
        [P("reference", "MPa", "reference design value"), L("factors", "-", "adjustment factors from the task's tables")],
        "MPa", "NDS-style factored design values", "wood, timber, nds, adjustment factor",
        lambda reference, factors: reference * math.prod(float(f) for f in factors),
        ("Fb 10 MPa with CD 1.15, CF 1.2", {"reference": 10, "factors": [1.15, 1.2]}, 13.8, "10 x 1.15 x 1.2"))
formula("overturning_sliding", D, "Overturning and sliding safety factors", "FS_ot = Mr/Mo; FS_sl = mu W / H",
        [P("weight", "kN", "stabilising weight"), P("arm", "m", "weight arm from the toe"), P("h", "kN", "horizontal force"),
         P("h_arm", "m", "force height"), P("mu", "-", "friction coefficient")], "- (overturning FS)", "Statics",
        "stability, overturning, sliding, equipment anchorage",
        lambda weight, arm, h, h_arm, mu: (weight * arm / (h * h_arm), {"fs_sliding": mu * weight / h}),
        ("100 kN, arm 1.5, H 25 at 2 m", {"weight": 100, "arm": 1.5, "h": 25, "h_arm": 2, "mu": 0.4}, 3.0, "150/50"))
formula("anchor_tension_overturning", D, "Anchor tension from equipment overturning",
        "T = (F h - 0.9 W b/2) / (b n_side)",
        [P("f", "kN", "lateral force"), P("h", "m", "height of force"), P("w", "kN", "weight"), P("b", "m", "anchor spacing"),
         P("n_side", "-", "anchors on the tension side"), P("dead_factor", "-", "resisting dead load factor", 0.9)],
        "kN per anchor", "Rigid-body statics", "anchor, seismic, wind, rooftop unit",
        lambda f, h, w, b, n_side, dead_factor: max(0.0, (f * h - dead_factor * w * b / 2) / (b * n_side)),
        ("20 kN at 1 m, W 10, b 1", {"f": 20, "h": 1, "w": 10, "b": 1, "n_side": 2}, 7.75, "(20 - 4.5)/2"),
        "no prying, no concrete breakout check")
