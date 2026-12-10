"""Electrical formulas. Table values (ampacities, impedances, factors) are inputs from the task's documents."""
import math

from ..core import need
from ._spec import L, P, Z, formula

D = "electrical"

formula("per_unit_change_base", D, "Per-unit impedance on a new base", "z2 = z1 (S2/S1) (V1/V2)^2",
        [P("z_pu", "pu", "impedance on old base"), P("s_old", "MVA", "old base"), P("s_new", "MVA", "new base"),
         P("v_old", "kV", "old base voltage", 1.0), P("v_new", "kV", "new base voltage", 1.0)], "pu", "Per-unit system",
        "per unit, base change, short circuit", lambda z_pu, s_old, s_new, v_old, v_new: z_pu * s_new / s_old * (v_old / v_new) ** 2,
        ("5.75 % at 1 MVA to 10 MVA", {"z_pu": 0.0575, "s_old": 1, "s_new": 10}, 0.575, "x 10"))
formula("per_unit_fault", D, "Three-phase fault current from total per-unit impedance", "I = S / (sqrt3 V z)",
        [P("z_total_pu", "pu", "total impedance to the fault"), P("s_base", "MVA", "base"), P("v_kv", "kV", "line voltage at fault")],
        "kA", "Per-unit symmetrical fault", "fault, short circuit, symmetrical",
        lambda z_total_pu, s_base, v_kv: (s_base / (math.sqrt(3) * v_kv * z_total_pu), {"fault_mva": s_base / z_total_pu}),
        ("10 MVA base, z 0.5, 0.4 kV", {"z_total_pu": 0.5, "s_base": 10, "v_kv": 0.4}, 28.867513, "20 MVA / (1.732 x 0.4)"))
formula("transformer_efficiency", D, "Transformer efficiency at a load fraction", "eff = x S pf / (x S pf + P0 + x^2 Pk)",
        [P("s_kva", "kVA", "rating"), P("load", "-", "load fraction"), P("pf", "-", "power factor"),
         Z("p0_kw", "kW", "no-load loss"), Z("pk_kw", "kW", "full-load copper loss")], "%", "Transformer loss model",
        "transformer, losses, efficiency",
        lambda s_kva, load, pf, p0_kw, pk_kw: (
            100 * load * s_kva * pf / (load * s_kva * pf + p0_kw + load ** 2 * pk_kw), {"loss_kw": p0_kw + load ** 2 * pk_kw}),
        ("1000 kVA at 50 %", {"s_kva": 1000, "load": 0.5, "pf": 1, "p0_kw": 1.5, "pk_kw": 10}, 99.206349, "500/504"))
formula("lumen_method", D, "Number of luminaires (lumen method)", "N = E A / (F UF MF)",
        [P("lux", "lx", "target illuminance"), P("area", "m2", "room area"), P("lumens", "lm", "per luminaire"),
         P("uf", "-", "utilisation factor"), P("mf", "-", "maintenance factor")], "- (exact count)", "Lumen method",
        "lighting, illuminance, luminaires",
        lambda lux, area, lumens, uf, mf: (lux * area / (lumens * uf * mf),
                                           {"luminaires": math.ceil(lux * area / (lumens * uf * mf) - 1e-9)}),
        ("500 lx, 100 m2", {"lux": 500, "area": 100, "lumens": 4000, "uf": 0.625, "mf": 0.8}, 25.0, "50000/2000"))
formula("point_illuminance", D, "Illuminance from a point source", "E = I cos(a) / d^2",
        [P("intensity", "cd", "intensity toward the point"), P("height", "m", "mounting height above the plane"),
         Z("offset", "m", "horizontal offset", 0.0)], "lx", "Inverse square and cosine laws", "lighting, point by point",
        lambda intensity, height, offset: intensity * height / math.hypot(height, offset) ** 3,
        ("1000 cd at 2 m", {"intensity": 1000, "height": 2}, 250.0, "1000/4"))
formula("ground_rod_resistance", D, "Single vertical ground rod resistance (Dwight)", "R = rho/(2 pi L) (ln(8L/d) - 1)",
        [P("rho", "ohm m", "soil resistivity"), P("length", "m", "rod length"), P("d", "m", "rod diameter")], "ohm",
        "Dwight formula (IEEE 142)", "grounding, earthing, ground rod",
        lambda rho, length, d: rho / (2 * math.pi * length) * (math.log(8 * length / d) - 1),
        ("100 ohm m, 3 m x 16 mm", {"rho": 100, "length": 3, "d": 0.016}, 33.4915, "5.3052 x (ln1500 - 1)"))
formula("harmonic_thd", D, "Total harmonic distortion", "THD = sqrt(sum h^2) / h1",
        [P("fundamental", "A or V", "fundamental"), L("harmonics", "A or V", "harmonic magnitudes")], "%", "IEEE 519 definition",
        "harmonics, thd, power quality",
        lambda fundamental, harmonics: 100 * math.sqrt(sum(float(h) ** 2 for h in harmonics)) / fundamental,
        ("100 with 3 and 4", {"fundamental": 100, "harmonics": [3, 4]}, 5.0, "5/100"))
formula("voltage_unbalance", D, "Voltage unbalance (NEMA)", "max |V - mean| / mean",
        [L("voltages", "V", "three line voltages")], "%", "NEMA MG-1 definition", "unbalance, motor, phases",
        lambda voltages: (need(len(voltages) == 3 and min(voltages) > 0, "need three voltages")
                          or 100 * max(abs(v - sum(voltages) / 3) for v in voltages) / (sum(voltages) / 3)),
        ("396, 400, 404", {"voltages": [396, 400, 404]}, 1.0, "4/400"))
formula("derated_ampacity", D, "Ampacity after correction factors", "I = I_table x product(factors) x runs",
        [P("table_a", "A", "table ampacity"), L("factors", "-", "temperature, grouping and other factors"),
         P("runs", "-", "parallel runs", 1.0)], "A", "Correction factor method", "derating, ampacity, grouping",
        lambda table_a, factors, runs: table_a * math.prod(float(f) for f in factors) * runs,
        ("200 A x 0.91 x 0.8", {"table_a": 200, "factors": [0.91, 0.8]}, 145.6, "200 x 0.728"))
formula("pv_energy_yield", D, "PV annual energy and DC/AC ratio", "E = Pdc x PSH x 365 x PR",
        [P("p_dc_kw", "kWp", "array rating"), P("psh", "h/day", "peak sun hours"), P("pr", "-", "performance ratio"),
         P("p_ac_kw", "kW", "inverter AC rating", 1.0)], "kWh/year", "Peak-sun-hour method", "solar, pv, yield, dc ac ratio",
        lambda p_dc_kw, psh, pr, p_ac_kw: (p_dc_kw * psh * 365 * pr, {"dc_ac_ratio": p_dc_kw / p_ac_kw}),
        ("100 kWp, 5 h, PR 0.8", {"p_dc_kw": 100, "psh": 5, "pr": 0.8, "p_ac_kw": 80}, 146000.0, "400 x 365"))
formula("rlc_resonance", D, "Series RLC resonance and Q", "f0 = 1/(2 pi sqrt(LC)); Q = sqrt(L/C)/R",
        [P("r", "ohm", "resistance"), P("l", "H", "inductance"), P("c", "F", "capacitance")], "Hz", "Circuit theory",
        "resonance, rlc, filter, q factor",
        lambda r, l, c: (1 / (2 * math.pi * math.sqrt(l * c)), {"q": math.sqrt(l / c) / r}),
        ("10 mH, 1 uF", {"r": 10, "l": 0.01, "c": 1e-6}, 1591.54943, "1e4 / (2 pi)"))
formula("generator_sizing", D, "Standby generator running and starting kVA",
        "run = kW/pf; start = run_base + motor kVA x start multiple",
        [P("running_kw", "kW", "running load"), P("pf", "-", "load power factor"), Z("motor_kva", "kVA", "largest motor"),
         P("start_multiple", "-", "starting / running kVA", 6.0)], "kVA (starting)", "kVA addition method",
        "generator, standby, motor starting",
        lambda running_kw, pf, motor_kva, start_multiple: (running_kw / pf + motor_kva * (start_multiple - 1),
                                                           {"running_kva": running_kw / pf}),
        ("80 kW pf 0.8, 20 kVA motor", {"running_kw": 80, "pf": 0.8, "motor_kva": 20}, 200.0, "100 + 20 x 5"),
        "motor is already counted in the running load; arithmetic sum is conservative")
