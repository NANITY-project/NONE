"""Civil formulas: hydrology, geotechnics, quantities and traffic. Soil and runoff parameters are inputs."""
import math

from ..core import need
from ._spec import A, L, P, Z, formula

D = "civil"


def _weighted(items):
    need(bool(items), "need [value, area] pairs")
    tot = sum(float(a) for _, a in items)
    need(tot > 0, "total area must be positive")
    return sum(float(v) * float(a) for v, a in items) / tot, {"total_area": tot}


formula("composite_coefficient", D, "Area-weighted runoff coefficient or curve number", "sum(v A) / sum(A)",
        [L("items", "[value, area]", "C or CN with its area")], "- (weighted value)", "Rational and NRCS methods",
        "composite, weighted, runoff coefficient, curve number", _weighted,
        ("C 0.9 on 1, 0.3 on 3", {"items": [[0.9, 1], [0.3, 3]]}, 0.45, "(0.9 + 0.9)/4"))
formula("sheet_flow_time", D, "Sheet flow travel time (TR-55)", "Tt = 0.007 (n L)^0.8 / (P2^0.5 s^0.4)",
        [P("n", "-", "sheet flow roughness"), P("length_ft", "ft", "flow length (<= 100 to 300 ft)"),
         P("p2_in", "in", "2-year 24-hour rainfall"), P("s", "ft/ft", "slope")], "h", "NRCS TR-55",
        "time of concentration, tr-55, sheet flow",
        lambda n, length_ft, p2_in, s: 0.007 * (n * length_ft) ** 0.8 / (p2_in ** 0.5 * s ** 0.4),
        ("n L = 1, P2 4 in, s = 1", {"n": 0.01, "length_ft": 100, "p2_in": 4, "s": 1}, 0.0035, "0.007/2"))
formula("vnotch_weir", D, "V-notch weir discharge", "Q = 8/15 Cd sqrt(2g) tan(theta/2) H^2.5",
        [P("h", "m", "head over the notch"), P("theta_deg", "deg", "notch angle", 90.0), P("cd", "-", "discharge coefficient", 0.58)],
        "m3/s", "Sharp-crested weir theory", "v notch, weir, triangular",
        lambda h, theta_deg, cd: 8 / 15 * cd * math.sqrt(2 * 9.80665) * math.tan(math.radians(theta_deg) / 2) * h ** 2.5,
        ("90 deg, 0.2 m", {"h": 0.2}, 0.0245102, "0.5333x0.58x4.4287x0.017889"))
formula("boussinesq_point_load", D, "Vertical stress below a point load", "sz = 3 Q z^3 / (2 pi R^5)",
        [P("q", "kN", "point load"), P("z", "m", "depth"), Z("r", "m", "radial offset", 0.0)], "kPa", "Boussinesq elastic solution",
        "stress increase, boussinesq, settlement",
        lambda q, z, r: 3 * q * z ** 3 / (2 * math.pi * math.hypot(r, z) ** 5),
        ("100 kN at 1 m depth", {"q": 100, "z": 1}, 47.746483, "300/(2 pi)"))
formula("stress_2to1", D, "Stress increase under a footing (2:1 spread)", "ds = P / ((B+z)(L+z))",
        [P("load", "kN", "column load"), P("b", "m", "width"), P("length", "m", "length"), Z("z", "m", "depth below base")],
        "kPa", "2:1 approximate method", "stress increase, footing, settlement",
        lambda load, b, length, z: load / ((b + z) * (length + z)),
        ("900 kN, 2x2 at 1 m", {"load": 900, "b": 2, "length": 2, "z": 1}, 100.0, "900/9"))
formula("infinite_slope_fs", D, "Infinite slope safety factor",
        "FS = (c + (g z cos^2 b - u) tan phi) / (g z sin b cos b)",
        [Z("c", "kPa", "cohesion"), Z("phi_deg", "deg", "friction angle"), P("gamma", "kN/m3", "unit weight"),
         P("z", "m", "depth of slip plane"), P("beta_deg", "deg", "slope angle"), Z("u", "kPa", "pore pressure", 0.0)],
        "- (FS)", "Infinite slope analysis", "slope stability, landslide",
        lambda c, phi_deg, gamma, z, beta_deg, u: (
            (c + (gamma * z * math.cos(math.radians(beta_deg)) ** 2 - u) * math.tan(math.radians(phi_deg)))
            / (gamma * z * math.sin(math.radians(beta_deg)) * math.cos(math.radians(beta_deg)))),
        ("dry sand, phi 30, slope 20", {"c": 0, "phi_deg": 30, "gamma": 18, "z": 2, "beta_deg": 20}, 1.5862596,
         "tan30/tan20 = 0.57735/0.36397"))
formula("pile_axial_capacity", D, "Static pile capacity from unit resistances", "Qall = (sum(fs perimeter L) + qb Ab) / FS",
        [L("layers", "[fs_kPa, length_m]", "unit shaft friction per layer"), P("d", "m", "pile diameter"),
         Z("qb", "kPa", "unit end bearing"), P("fs", "-", "safety factor")], "kN (allowable)", "Static analysis method",
        "pile, deep foundation, skin friction, end bearing",
        lambda layers, d, qb, fs: (
            (sum(float(f) * math.pi * d * float(ln) for f, ln in layers) + qb * math.pi * d * d / 4) / fs,
            {"shaft_kn": sum(float(f) * math.pi * d * float(ln) for f, ln in layers), "base_kn": qb * math.pi * d * d / 4}),
        ("50 kPa x 10 m, d 0.5, qb 1000, FS 2", {"layers": [[50, 10]], "d": 0.5, "qb": 1000, "fs": 2}, 490.87385,
         "(785.40 + 196.35)/2"))
formula("coulomb_active_pressure", D, "Coulomb active earth pressure coefficient (vertical wall, level fill)",
        "Ka = cos^2 phi / (cos d (1 + sqrt(sin(phi+d) sin phi / cos d))^2)",
        [P("phi_deg", "deg", "friction angle"), Z("delta_deg", "deg", "wall friction", 0.0)], "- (Ka)", "Coulomb wedge theory",
        "coulomb, earth pressure, retaining wall",
        lambda phi_deg, delta_deg: (math.cos(math.radians(phi_deg)) ** 2 / (math.cos(math.radians(delta_deg)) * (
            1 + math.sqrt(math.sin(math.radians(phi_deg + delta_deg)) * math.sin(math.radians(phi_deg))
                          / math.cos(math.radians(delta_deg)))) ** 2)),
        ("phi 30, smooth wall", {"phi_deg": 30}, 0.3333333, "equals Rankine (1 - 0.5)/(1 + 0.5)"))
formula("relative_compaction", D, "Relative compaction from a field density test", "RC = (wet/(1+w)) / MDD x 100",
        [P("wet_density", "kg/m3", "field wet density"), Z("w_pct", "%", "water content"), P("mdd", "kg/m3", "maximum dry density")],
        "%", "Proctor comparison", "compaction, proctor, field density",
        lambda wet_density, w_pct, mdd: wet_density / (1 + w_pct / 100) / mdd * 100,
        ("2100 wet at 12 %, MDD 1950", {"wet_density": 2100, "w_pct": 12, "mdd": 1950}, 96.153846, "1875/1950"))
formula("swell_shrink_volumes", D, "Bank, loose and compacted volumes", "loose = bank (1+swell); compacted = bank (1-shrink)",
        [P("bank", "m3", "bank volume"), Z("swell_pct", "%", "swell"), Z("shrink_pct", "%", "shrinkage"),
         P("truck", "m3", "truck loose capacity", 10.0)], "m3 (loose)", "Earthwork volume relations",
        "swell, shrinkage, haul, trucks",
        lambda bank, swell_pct, shrink_pct, truck: (bank * (1 + swell_pct / 100), {
            "compacted": bank * (1 - shrink_pct / 100), "truck_loads": math.ceil(bank * (1 + swell_pct / 100) / truck - 1e-9)}),
        ("1000 bank, 25 % swell", {"bank": 1000, "swell_pct": 25, "shrink_pct": 10}, 1250.0, "1000 x 1.25"))


def _grid(depths, cell_area):
    need(len(depths) >= 2 and all(len(r) == len(depths[0]) >= 2 for r in depths), "depths must be a rectangular grid, 2x2 or larger")
    cells = [(depths[i][j] + depths[i + 1][j] + depths[i][j + 1] + depths[i + 1][j + 1]) / 4 * cell_area
             for i in range(len(depths) - 1) for j in range(len(depths[0]) - 1)]
    return sum(cells), {"cut": sum(c for c in cells if c > 0), "fill": -sum(c for c in cells if c < 0)}


formula("earthwork_grid", D, "Cut and fill from a grid of depths", "V = sum(cell area x mean of 4 corners)",
        [L("depths", "[[...], ...]", "grid of existing minus proposed; + is cut"), P("cell_area", "m2", "area of one cell")],
        "m3 (net, + cut)", "Four-point grid method", "grading, cut fill, borrow pit", _grid,
        ("one 100 m2 cell", {"depths": [[1, 1], [2, 2]], "cell_area": 100}, 150.0, "mean 1.5 x 100"),
        "cells containing both cut and fill are netted")
formula("rebar_mass", D, "Reinforcing steel mass", "m = pi/4 d^2 x 7850 x L x count",
        [P("d", "mm", "bar diameter"), P("length", "m", "bar length"), P("count", "-", "number of bars", 1.0)], "kg",
        "Steel density 7850 kg/m3", "quantity takeoff, rebar, tonnage",
        lambda d, length, count: math.pi / 4 * (d / 1000) ** 2 * 7850 * length * count,
        ("10 bars of 16 mm x 6 m", {"d": 16, "length": 6, "count": 10}, 94.700, "1.5783 kg/m x 60 m"))
formula("concrete_takeoff", D, "Concrete volume with waste", "V = L W T n (1 + waste)",
        [P("length", "m", "length"), P("width", "m", "width"), P("thickness", "m", "thickness"), P("count", "-", "number", 1.0),
         Z("waste_pct", "%", "waste", 0.0)], "m3", "Geometry", "quantity takeoff, concrete, volume",
        lambda length, width, thickness, count, waste_pct: length * width * thickness * count * (1 + waste_pct / 100),
        ("4 pads 2x2x0.5, 5 %", {"length": 2, "width": 2, "thickness": 0.5, "count": 4, "waste_pct": 5}, 8.4, "8 x 1.05"))
formula("peak_hour_factor", D, "Peak hour factor and design flow rate", "PHF = V / (4 V15); flow = V / PHF",
        [L("counts", "veh", "four consecutive 15-minute counts")], "- (PHF)", "Highway Capacity Manual definition",
        "traffic, phf, peak hour",
        lambda counts: (need(len(counts) == 4 and max(counts) > 0, "need four counts") or sum(counts) / (4 * max(counts)),
                        {"hourly_volume": sum(counts), "flow_rate": 4 * max(counts)}),
        ("200, 250, 300, 250", {"counts": [200, 250, 300, 250]}, 0.8333333, "1000/1200"))
formula("drainage_pipe_slope_fall", D, "Fall and invert along a pipe run", "downstream = upstream - s L",
        [A("upstream_invert", "m", "upstream invert level"), P("length", "m", "run"), P("slope_pct", "%", "slope")],
        "m (downstream invert)", "Geometry", "invert, pipe run, fall",
        lambda upstream_invert, length, slope_pct: upstream_invert - length * slope_pct / 100,
        ("100 m at 1 % from 10.0", {"upstream_invert": 10, "length": 100, "slope_pct": 1}, 9.0, "10 - 1"))
