"""HVAC, thermal, piping and machine-element formulas."""
import math

from ..core import need
from ._spec import A, L, P, Z, formula

D = "mechanical"

formula("mixed_air", D, "Mixed air state from two streams", "x_mix = (q1 x1 + q2 x2)/(q1 + q2)",
        [P("q1", "flow", "stream 1"), A("x1", "degC or g/kg", "property of stream 1"), Z("q2", "flow", "stream 2"),
         A("x2", "degC or g/kg", "property of stream 2")], "same as x", "Mass balance (equal densities)",
        "mixed air, outdoor air, ahu", lambda q1, x1, q2, x2: (q1 * x1 + q2 * x2) / (q1 + q2),
        ("80 % at 24, 20 % at 35", {"q1": 8, "x1": 24, "q2": 2, "x2": 35}, 26.2, "(192 + 70)/10"))
formula("ventilation_outdoor_air", D, "Breathing-zone outdoor air (ASHRAE 62.1 form)", "Voz = (Rp Pz + Ra Az) / Ez",
        [Z("rp", "L/s/person", "per person rate"), Z("pz", "persons", "occupants"), Z("ra", "L/s/m2", "area rate"),
         Z("az", "m2", "floor area"), P("ez", "-", "air distribution effectiveness", 1.0)], "L/s", "ASHRAE 62.1 ventilation rate procedure",
        "ventilation, outdoor air, 62.1", lambda rp, pz, ra, az, ez: (rp * pz + ra * az) / ez,
        ("20 people, 200 m2", {"rp": 2.5, "pz": 20, "ra": 0.3, "az": 200}, 110.0, "50 + 60"))
formula("air_changes", D, "Air change rate and airflow", "ACH = 3600 Q / V",
        [P("q", "m3/s", "airflow"), P("volume", "m3", "room volume")], "1/h", "Definition", "air changes, ach, exhaust",
        lambda q, volume: 3600 * q / volume, ("1 m3/s in 600 m3", {"q": 1, "volume": 600}, 6.0, "3600/600"))
formula("duct_velocity_pressure", D, "Duct velocity and velocity pressure", "v = Q/A; pv = rho v^2 / 2",
        [P("q", "m3/s", "airflow"), P("area", "m2", "duct area"), P("rho", "kg/m3", "density", 1.2)], "Pa",
        "Bernoulli", "duct, velocity pressure, fitting loss",
        lambda q, area, rho: (rho * (q / area) ** 2 / 2, {"velocity_m_s": q / area}),
        ("2 m3/s in 0.2 m2", {"q": 2, "area": 0.2}, 60.0, "0.6 x 100"))
formula("valve_cv", D, "Control valve flow coefficient (liquid)", "Cv = Q sqrt(SG/dP)",
        [P("q_gpm", "gpm", "flow"), P("dp_psi", "psi", "pressure drop"), P("sg", "-", "specific gravity", 1.0)], "- (Cv)",
        "IEC 60534 / ISA liquid sizing", "control valve, cv, authority",
        lambda q_gpm, dp_psi, sg: (q_gpm * math.sqrt(sg / dp_psi), {"kv": 0.865 * q_gpm * math.sqrt(sg / dp_psi)}),
        ("100 gpm at 4 psi", {"q_gpm": 100, "dp_psi": 4}, 50.0, "100/2"), "non-choked, turbulent flow")
formula("expansion_tank", D, "Diaphragm expansion tank volume", "Vt = Vs (v_hot/v_cold - 1) / (1 - P_fill/P_max)",
        [P("system_volume", "L", "water volume"), P("rho_cold", "kg/m3", "density at fill"), P("rho_hot", "kg/m3", "density hot"),
         P("p_fill", "kPa abs", "precharge, absolute"), P("p_max", "kPa abs", "maximum, absolute")], "L (tank volume)",
        "Closed system expansion", "expansion tank, chilled water, heating",
        lambda system_volume, rho_cold, rho_hot, p_fill, p_max: (
            need(p_max > p_fill, "p_max must exceed p_fill") or system_volume * (rho_cold / rho_hot - 1) / (1 - p_fill / p_max)),
        ("1000 L, 1000 to 970, 200/400 kPa", {"system_volume": 1000, "rho_cold": 1000, "rho_hot": 970, "p_fill": 200, "p_max": 400},
         61.85567, "30.928/0.5"))
formula("composite_wall_u", D, "Overall U value of layers in series", "U = 1 / (Rsi + sum t/k + Rse)",
        [L("layers", "[t_m, k_W_mK]", "layers"), Z("r_si", "m2K/W", "inside film", 0.13), Z("r_se", "m2K/W", "outside film", 0.04)],
        "W/m2K", "Series thermal resistance", "u value, insulation, envelope",
        lambda layers, r_si, r_se: 1 / (r_si + r_se + sum(float(t) / float(k) for t, k in layers)),
        ("100 mm of k 0.04", {"layers": [[0.1, 0.04]]}, 0.3745318, "1/2.67"))
formula("critical_insulation_radius", D, "Critical insulation radius of a cylinder", "r = k/h",
        [P("k", "W/mK", "insulation conductivity"), P("h", "W/m2K", "outside coefficient")], "m", "Heat transfer",
        "insulation, pipe, critical radius", lambda k, h: k / h, ("k 0.05, h 10", {"k": 0.05, "h": 10}, 0.005, "0.05/10"))
formula("radiation_exchange", D, "Grey surface radiation to large surroundings", "q = eps sigma A (T1^4 - T2^4)",
        [P("emissivity", "-", "emissivity"), P("area", "m2", "area"), P("t1_k", "K", "surface"), P("t2_k", "K", "surroundings")],
        "W", "Stefan-Boltzmann law", "radiation, emissivity",
        lambda emissivity, area, t1_k, t2_k: emissivity * 5.670374e-8 * area * (t1_k ** 4 - t2_k ** 4),
        ("black 1 m2, 400 K to 300 K", {"emissivity": 1, "area": 1, "t1_k": 400, "t2_k": 300}, 992.3155, "5.670374e-8 x 1.75e10"))
formula("fin_efficiency", D, "Straight fin efficiency and heat rate", "m = sqrt(2h/(k t)); eff = tanh(mL)/(mL)",
        [P("h", "W/m2K", "coefficient"), P("k", "W/mK", "fin conductivity"), P("t", "m", "thickness"), P("length", "m", "length")],
        "- (efficiency)", "1D fin with adiabatic tip", "fin, extended surface",
        lambda h, k, t, length: math.tanh(math.sqrt(2 * h / (k * t)) * length) / (math.sqrt(2 * h / (k * t)) * length),
        ("mL = 1", {"h": 100, "k": 200, "t": 0.001, "length": 0.0316227766}, 0.7615942, "tanh 1"))
formula("compressor_power", D, "Isentropic compression power", "W = m cp T1 ((p2/p1)^((g-1)/g) - 1) / eff",
        [P("m_dot", "kg/s", "mass flow"), P("t1_k", "K", "inlet temperature"), P("p_ratio", "-", "p2/p1"),
         P("cp", "J/kgK", "specific heat", 1005.0), P("gamma", "-", "ratio of heats", 1.4), P("eff", "-", "isentropic efficiency", 1.0)],
        "W", "Ideal gas isentropic relations", "compressor, isentropic",
        lambda m_dot, t1_k, p_ratio, cp, gamma, eff: m_dot * cp * t1_k * (p_ratio ** ((gamma - 1) / gamma) - 1) / eff,
        ("1 kg/s, 300 K, ratio 2", {"m_dot": 1, "t1_k": 300, "p_ratio": 2}, 66028.0, "301500 x 0.219014"))
formula("ideal_gas_density", D, "Gas density from the ideal gas law", "rho = p M / (R T)",
        [P("p_pa", "Pa", "absolute pressure"), P("t_k", "K", "temperature"), P("molar_mass", "g/mol", "molar mass")], "kg/m3",
        "Ideal gas law", "gas, density", lambda p_pa, t_k, molar_mass: p_pa * molar_mass / 1000 / (8.314462618 * t_k),
        ("air at 101325 Pa, 288.15 K", {"p_pa": 101325, "t_k": 288.15, "molar_mass": 28.965}, 1.22501, "standard atmosphere"))
formula("spur_gear_forces", D, "Spur gear tooth forces and ratio", "Ft = 2T/d; Fr = Ft tan(phi)",
        [P("torque", "N m", "pinion torque"), P("module", "mm", "module"), P("z1", "-", "pinion teeth"), P("z2", "-", "gear teeth"),
         P("pressure_angle", "deg", "pressure angle", 20.0)], "N (tangential)", "Involute gear statics", "gear, tooth force, ratio",
        lambda torque, module, z1, z2, pressure_angle: (2000 * torque / (module * z1), {
            "radial_n": 2000 * torque / (module * z1) * math.tan(math.radians(pressure_angle)), "ratio": z2 / z1,
            "output_torque": torque * z2 / z1, "center_distance_mm": module * (z1 + z2) / 2}),
        ("50 N m, m 2, 25 teeth", {"torque": 50, "module": 2, "z1": 25, "z2": 75}, 2000.0, "100000/50"))
formula("belt_tensions", D, "Flat belt tensions at slip", "T1/T2 = e^(mu theta); (T1-T2) v = P",
        [P("power", "W", "transmitted power"), P("v", "m/s", "belt speed"), P("mu", "-", "friction"), P("wrap_deg", "deg", "wrap angle")],
        "N (tight side)", "Euler-Eytelwein", "belt, pulley, tension",
        lambda power, v, mu, wrap_deg: (power / v / (1 - math.exp(-mu * math.radians(wrap_deg))),
                                        {"slack_n": power / v / (math.exp(mu * math.radians(wrap_deg)) - 1)}),
        ("5 kW, 10 m/s, mu 0.3, 180 deg", {"power": 5000, "v": 10, "mu": 0.3, "wrap_deg": 180}, 819.1, "500/(1 - e^-0.942478)"))
formula("power_screw_torque", D, "Torque to raise a load with a square thread", "T = F dm/2 (l + pi mu dm)/(pi dm - mu l)",
        [P("f", "N", "load"), P("dm", "mm", "mean diameter"), P("lead", "mm", "lead"), Z("mu", "-", "thread friction")], "N m",
        "Shigley power screws", "power screw, lead screw, jack",
        lambda f, dm, lead, mu: (f * dm / 2000 * (lead + math.pi * mu * dm) / (math.pi * dm - mu * lead),
                                 {"efficiency": f * lead / 1000 / (2 * math.pi * f * dm / 2000 * (lead + math.pi * mu * dm)
                                                                   / (math.pi * dm - mu * lead))}),
        ("frictionless, 1000 N, lead 5", {"f": 1000, "dm": 20, "lead": 5, "mu": 0}, 0.7957747, "F l / (2 pi) = 5000/6283"))
formula("press_fit_pressure", D, "Interference fit contact pressure (same material, solid shaft)", "p = E delta (D^2 - d^2)/(2 d D^2)",
        [P("e", "MPa", "modulus"), P("interference", "mm", "diametral interference"), P("d", "mm", "fit diameter"),
         P("d_outer", "mm", "hub outer diameter")], "MPa", "Lame thick cylinder", "interference fit, shrink fit",
        lambda e, interference, d, d_outer: (need(d_outer > d, "d_outer must exceed d")
                                             or e * interference * (d_outer ** 2 - d ** 2) / (2 * d * d_outer ** 2)),
        ("steel, 0.05 on 50 in 100", {"e": 200000, "interference": 0.05, "d": 50, "d_outer": 100}, 75.0, "10000 x 0.0075"))
formula("key_stresses", D, "Parallel key shear and bearing", "F = 2T/d; tau = F/(w L); sb = 2F/(h L)",
        [P("torque", "N m", "torque"), P("d", "mm", "shaft"), P("w", "mm", "key width"), P("h", "mm", "key height"),
         P("length", "mm", "key length")], "MPa (shear)", "Machine design", "key, keyway, coupling",
        lambda torque, d, w, h, length: (2000 * torque / d / (w * length), {"bearing_mpa": 4000 * torque / d / (h * length)}),
        ("200 N m, 40 shaft", {"torque": 200, "d": 40, "w": 12, "h": 8, "length": 50}, 16.666667, "10000/600"))
