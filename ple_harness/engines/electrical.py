"""Electrical power distribution, conductors, fault current and PV interconnection formulas.

Code tables (ampacities, correction factors, K constants by installation) are NOT stored here: they are
inputs, taken from the task's own documents. What is stored is the arithmetic around them.
"""
from __future__ import annotations

import math

from .core import I, R, calc, g6, need, nonneg, positive

D = "electrical"
S3 = math.sqrt(3.0)

# Resistivity at 20 C (ohm mm^2 / m) and temperature coefficient at 20 C (1/K): annealed copper, aluminium.
_RHO20 = {"cu": 0.017241, "al": 0.0282}
_ALPHA20 = {"cu": 0.00393, "al": 0.00403}


def _mat(material: str) -> str:
    m = material.strip().lower()
    m = {"copper": "cu", "aluminum": "al", "aluminium": "al"}.get(m, m)
    need(m in _RHO20, "material must be 'cu' or 'al'")
    return m


@calc("single_phase_current", D, "Single-phase load current",
      "Line current of a single-phase load from real power.",
      "I = P / (V * pf * efficiency)",
      [I("p_w", "num", "W", "real power (output power if efficiency < 1)"), I("v", "num", "V", "line voltage"),
       I("pf", "num", "-", "power factor", 1.0), I("eff", "num", "-", "efficiency 0..1", 1.0)],
      "A", "basic circuit theory", "branch circuit or feeder current, single-phase equipment",
      "for motors pass output power with efficiency; for loads rated in VA use pf = 1 and p_w = VA",
      ("current", "amps", "load", "single phase", "branch circuit"))
def single_phase_current(p_w: float, v: float, pf: float, eff: float) -> dict:
    positive(p_w=p_w, v=v, pf=pf, eff=eff)
    need(pf <= 1 and eff <= 1, "pf and eff must be <= 1")
    i = p_w / (v * pf * eff)
    return R(i, "A", [f"I = {g6(p_w)} / ({g6(v)} * {g6(pf)} * {g6(eff)}) = {g6(i)} A"])


@calc("three_phase_current", D, "Three-phase load current",
      "Line current of a balanced three-phase load from real power.",
      "I = P / (sqrt(3) * V_LL * pf * efficiency)",
      [I("p_w", "num", "W", "real power (output power if efficiency < 1)"), I("v_ll", "num", "V", "line-to-line voltage"),
       I("pf", "num", "-", "power factor", 1.0), I("eff", "num", "-", "efficiency 0..1", 1.0)],
      "A", "basic circuit theory", "feeder current, motor, panel or service current for balanced three-phase loads",
      "balanced loads only; for loads in VA use pf = 1 and p_w = VA",
      ("current", "amps", "load", "three phase", "feeder", "service"))
def three_phase_current(p_w: float, v_ll: float, pf: float, eff: float) -> dict:
    positive(p_w=p_w, v_ll=v_ll, pf=pf, eff=eff)
    need(pf <= 1 and eff <= 1, "pf and eff must be <= 1")
    i = p_w / (S3 * v_ll * pf * eff)
    return R(i, "A", [f"I = {g6(p_w)} / (1.7320508 * {g6(v_ll)} * {g6(pf)} * {g6(eff)}) = {g6(i)} A"])


@calc("power_from_current", D, "Apparent, real and reactive power from current",
      "kVA, kW and kvar from line current, voltage and power factor.",
      "S = V I (1 phase) or sqrt(3) V I (3 phase); P = S pf; Q = S sqrt(1 - pf^2)",
      [I("i", "num", "A", "line current"), I("v", "num", "V", "line voltage (line-to-line for 3 phase)"),
       I("phases", "int", "1 or 3", "number of phases", 3), I("pf", "num", "-", "power factor", 1.0)],
      "VA", "basic circuit theory", "convert a known current into load size", "",
      ("kva", "kw", "kvar", "power", "apparent"))
def power_from_current(i: float, v: float, phases: int, pf: float) -> dict:
    positive(i=i, v=v, pf=pf)
    need(phases in (1, 3) and pf <= 1, "phases must be 1 or 3 and pf <= 1")
    s = (S3 if phases == 3 else 1.0) * v * i
    return R(s, "VA", [f"S = {g6(s)} VA"], p_w=s * pf, q_var=s * math.sqrt(1 - pf * pf))


@calc("transformer_full_load_current", D, "Transformer full-load current",
      "Rated current of a transformer winding from kVA and voltage.",
      "I = kVA * 1000 / (sqrt(3) V_LL) for 3 phase, kVA * 1000 / V for 1 phase",
      [I("kva", "num", "kVA", "rated apparent power"), I("v", "num", "V", "winding voltage (line-to-line for 3 phase)"),
       I("phases", "int", "1 or 3", "phases", 3)],
      "A", "basic circuit theory", "primary and secondary currents, OCPD and conductor sizing for transformers", "",
      ("transformer", "fla", "full load", "primary", "secondary"))
def transformer_full_load_current(kva: float, v: float, phases: int) -> dict:
    positive(kva=kva, v=v)
    need(phases in (1, 3), "phases must be 1 or 3")
    i = kva * 1000.0 / ((S3 if phases == 3 else 1.0) * v)
    return R(i, "A", [f"I = {g6(kva)} kVA * 1000 / ({'1.7320508 * ' if phases == 3 else ''}{g6(v)}) = {g6(i)} A"])


@calc("transformer_fault_current", D, "Bolted fault current at transformer secondary",
      "Available symmetrical fault current at the secondary terminals from kVA, voltage and impedance, "
      "optionally including the utility source.",
      "I_sc = FLA / ((Z_xfmr% + Z_source%) / 100); Z_source% = kVA / (1000 * source_sc_MVA) * 100",
      [I("kva", "num", "kVA", "transformer rating"), I("v", "num", "V", "secondary voltage (line-to-line for 3 phase)"),
       I("z_pct", "num", "percent", "transformer impedance, nameplate"),
       I("phases", "int", "1 or 3", "phases", 3),
       I("source_sc_mva", "num", "MVA", "utility short-circuit MVA at the primary; 0 = infinite bus", 0.0)],
      "A", "IEEE 141 / IEEE 242 short-circuit methods", "available fault current at a transformer, equipment SCCR / AIC checks",
      "magnitude addition of impedances (conservative); infinite bus gives the highest value; single-phase line-to-ground "
      "faults on centre-tapped secondaries can be higher than the line-to-line value returned here",
      ("fault current", "short circuit", "aic", "sccr", "available fault", "transformer"))
def transformer_fault_current(kva: float, v: float, z_pct: float, phases: int, source_sc_mva: float) -> dict:
    positive(kva=kva, v=v, z_pct=z_pct)
    nonneg(source_sc_mva=source_sc_mva)
    need(phases in (1, 3), "phases must be 1 or 3")
    fla = kva * 1000.0 / ((S3 if phases == 3 else 1.0) * v)
    z_src = kva / (1000.0 * source_sc_mva) * 100.0 if source_sc_mva > 0 else 0.0
    isc = fla / ((z_pct + z_src) / 100.0)
    return R(isc, "A", [f"FLA = {g6(fla)} A", f"Z_total = {g6(z_pct)} + {g6(z_src)} = {g6(z_pct + z_src)} percent",
                         f"I_sc = {g6(fla)} / {g6((z_pct + z_src) / 100)} = {g6(isc)} A"], fla_a=fla)


@calc("fault_current_point_to_point", D, "Point-to-point fault current down a feeder",
      "Fault current at the far end of a conductor run from the fault current at its source.",
      "f = sqrt(3) L I_up / (C n V) [3 phase] or 2 L I_up / (C n V) [1 phase]; M = 1/(1+f); I_down = I_up M",
      [I("i_up_a", "num", "A", "available fault current at the upstream end"),
       I("length_ft", "num", "ft", "one-way conductor length"),
       I("c_value", "num", "-", "conductor constant C from the published table for the size, material and raceway"),
       I("v_ll", "num", "V", "line-to-line voltage"), I("parallel_sets", "int", "-", "conductors per phase", 1),
       I("phases", "int", "1 or 3", "phases", 3)],
      "A", "Bussmann 'Short-Circuit Current Calculations' point-to-point method",
      "fault current at panels and equipment downstream of a known fault level",
      "C values come from the table in the task or the method's source; ignores motor contribution and upstream X/R",
      ("fault current", "short circuit", "point to point", "downstream", "panel", "aic"))
def fault_current_point_to_point(i_up_a: float, length_ft: float, c_value: float, v_ll: float, parallel_sets: int,
                                 phases: int) -> dict:
    positive(i_up_a=i_up_a, length_ft=length_ft, c_value=c_value, v_ll=v_ll, parallel_sets=parallel_sets)
    need(phases in (1, 3), "phases must be 1 or 3")
    f = (S3 if phases == 3 else 2.0) * length_ft * i_up_a / (c_value * parallel_sets * v_ll)
    m = 1.0 / (1.0 + f)
    return R(i_up_a * m, "A", [f"f = {g6(f)}; M = 1/(1+f) = {g6(m)}", f"I_down = {g6(i_up_a)} * {g6(m)} = {g6(i_up_a * m)} A"],
             f_factor=f, multiplier=m)


@calc("conductor_resistance", D, "Conductor DC resistance at temperature",
      "DC resistance of a copper or aluminium conductor from cross-section and length, corrected to temperature.",
      "R = rho20 * L / A * (1 + alpha20 (T - 20)); rho20 Cu = 0.017241, Al = 0.0282 ohm mm2/m",
      [I("material", "str", "cu|al", "conductor material"), I("area_mm2", "num", "mm2", "cross-sectional area"),
       I("length_m", "num", "m", "one-way length"), I("temp_c", "num", "C", "conductor temperature", 20.0)],
      "ohm", "IEC 60228 / standard resistivity of annealed copper and aluminium",
      "voltage drop, losses and fault loop calculations when no resistance table is given",
      "table resistances from the task (which include stranding and AC effects) take precedence over this ideal solid-conductor value",
      ("resistance", "conductor", "cable", "wire", "ohm"))
def conductor_resistance(material: str, area_mm2: float, length_m: float, temp_c: float) -> dict:
    m = _mat(material)
    positive(area_mm2=area_mm2, length_m=length_m)
    r = _RHO20[m] * length_m / area_mm2 * (1 + _ALPHA20[m] * (temp_c - 20.0))
    return R(r, "ohm", [f"R = {_RHO20[m]} * {g6(length_m)} / {g6(area_mm2)} * (1 + {_ALPHA20[m]} * ({g6(temp_c)} - 20)) = {g6(r)} ohm"])


@calc("voltage_drop_resistive", D, "Voltage drop from conductor size (resistive)",
      "Voltage drop and percent drop from material, area, length and current, ignoring reactance.",
      "VD = k I R_one_way, k = 2 (1 phase) or sqrt(3) (3 phase); R from resistivity at the conductor temperature",
      [I("material", "str", "cu|al", "conductor material"), I("area_mm2", "num", "mm2", "conductor area"),
       I("length_m", "num", "m", "one-way length"), I("current_a", "num", "A", "load current"),
       I("v_nominal", "num", "V", "nominal voltage for the percent figure"),
       I("phases", "int", "1 or 3", "phases", 3), I("temp_c", "num", "C", "conductor temperature", 75.0)],
      "V", "basic circuit theory", "quick voltage drop for small or short circuits, or as a cross-check",
      "ignores reactance and conduit effects; large conductors (above about 50 mm2) need the impedance method",
      ("voltage drop", "feeder", "branch circuit", "conductor size", "percent drop"))
def voltage_drop_resistive(material: str, area_mm2: float, length_m: float, current_a: float, v_nominal: float,
                           phases: int, temp_c: float) -> dict:
    m = _mat(material)
    positive(area_mm2=area_mm2, length_m=length_m, current_a=current_a, v_nominal=v_nominal)
    need(phases in (1, 3), "phases must be 1 or 3")
    r = _RHO20[m] * length_m / area_mm2 * (1 + _ALPHA20[m] * (temp_c - 20.0))
    vd = (2.0 if phases == 1 else S3) * current_a * r
    return R(vd, "V", [f"R one way = {g6(r)} ohm", f"VD = {'2' if phases == 1 else '1.7320508'} * {g6(current_a)} * {g6(r)} = {g6(vd)} V",
                       f"{g6(vd / v_nominal * 100)} percent of {g6(v_nominal)} V"], percent=vd / v_nominal * 100)


@calc("voltage_drop_impedance", D, "Voltage drop from R and X per length",
      "Voltage drop from tabulated resistance and reactance per km (the impedance method).",
      "VD = k I (L/1000) (R cos(phi) + X sin(phi)), k = 2 (1 phase) or sqrt(3) (3 phase)",
      [I("current_a", "num", "A", "load current"), I("length_m", "num", "m", "one-way length"),
       I("r_ohm_per_km", "num", "ohm/km", "AC resistance from the task's table"),
       I("x_ohm_per_km", "num", "ohm/km", "reactance from the task's table"),
       I("v_nominal", "num", "V", "nominal voltage for the percent figure"), I("pf", "num", "-", "load power factor (lagging)", 0.9),
       I("phases", "int", "1 or 3", "phases", 3)],
      "V", "standard AC voltage-drop approximation (IEC 60364 Annex G, NEC Chapter 9 Table 9 method)",
      "feeder voltage drop with published conductor impedances",
      "approximation is accurate for typical power factors; convert Z per 1000 ft to per km (x 3.28084) if the table is imperial",
      ("voltage drop", "impedance", "feeder", "reactance", "percent drop"))
def voltage_drop_impedance(current_a: float, length_m: float, r_ohm_per_km: float, x_ohm_per_km: float,
                           v_nominal: float, pf: float, phases: int) -> dict:
    positive(current_a=current_a, length_m=length_m, v_nominal=v_nominal, pf=pf)
    nonneg(r_ohm_per_km=r_ohm_per_km, x_ohm_per_km=x_ohm_per_km)
    need(pf <= 1 and phases in (1, 3), "pf <= 1 and phases must be 1 or 3")
    k = 2.0 if phases == 1 else S3
    sin = math.sqrt(1 - pf * pf)
    vd = k * current_a * length_m / 1000.0 * (r_ohm_per_km * pf + x_ohm_per_km * sin)
    return R(vd, "V", [f"VD = {g6(k)} * {g6(current_a)} * {g6(length_m / 1000)} * ({g6(r_ohm_per_km)}*{g6(pf)} + {g6(x_ohm_per_km)}*{g6(sin)}) = {g6(vd)} V",
                       f"{g6(vd / v_nominal * 100)} percent of {g6(v_nominal)} V"], percent=vd / v_nominal * 100)


@calc("voltage_drop_cmil", D, "Voltage drop, circular-mil formula (US units)",
      "Voltage drop from circular mils, feet and amps with a resistivity constant K.",
      "VD = 2 K I L / CM (1 phase); VD = sqrt(3) K I L / CM (3 phase); K = 12.9 Cu, 21.2 Al (ohm-cmil/ft at 75 C)",
      [I("current_a", "num", "A", "load current"), I("length_ft", "num", "ft", "one-way length"),
       I("cmil", "num", "circular mils", "conductor area (1 kcmil = 1000 cmil)"),
       I("material", "str", "cu|al", "material for the default K", "cu"),
       I("v_nominal", "num", "V", "nominal voltage for the percent figure"), I("phases", "int", "1 or 3", "phases", 1),
       I("k_override", "num", "ohm-cmil/ft", "use this K instead of the default (0 = default)", 0.0)],
      "V", "NEC informational note on voltage drop; K values per NEC Chapter 9 conductor properties",
      "US-unit voltage drop checks", "default K applies at 75 C; check the K the task or code edition specifies",
      ("voltage drop", "cmil", "circular mil", "awg", "kcmil", "us units"))
def voltage_drop_cmil(current_a: float, length_ft: float, cmil: float, material: str, v_nominal: float, phases: int,
                      k_override: float) -> dict:
    m = _mat(material)
    positive(current_a=current_a, length_ft=length_ft, cmil=cmil, v_nominal=v_nominal)
    need(phases in (1, 3), "phases must be 1 or 3")
    k = k_override if k_override > 0 else {"cu": 12.9, "al": 21.2}[m]
    vd = (2.0 if phases == 1 else S3) * k * current_a * length_ft / cmil
    return R(vd, "V", [f"VD = {'2' if phases == 1 else '1.7320508'} * {g6(k)} * {g6(current_a)} * {g6(length_ft)} / {g6(cmil)} = {g6(vd)} V",
                       f"{g6(vd / v_nominal * 100)} percent"], percent=vd / v_nominal * 100)


@calc("min_ampacity_continuous", D, "Minimum conductor / OCPD rating for continuous load",
      "Continuous load counted at 125 percent plus non-continuous load at 100 percent.",
      "I_min = factor * I_continuous + I_noncontinuous, factor = 1.25",
      [I("i_continuous", "num", "A", "continuous load current (3 hours or more)"),
       I("i_noncontinuous", "num", "A", "non-continuous load current", 0.0), I("factor", "num", "-", "continuous-load factor", 1.25)],
      "A", "NEC 210.19(A)(1), 210.20(A), 215.2(A)(1), 215.3 (125 percent rule)",
      "branch circuit and feeder minimum size before temperature and bundling correction",
      "this is the load-side minimum; still apply correction/adjustment factors and the terminal temperature limit",
      ("125 percent", "continuous load", "ocpd", "breaker", "minimum ampacity", "nec"))
def min_ampacity_continuous(i_continuous: float, i_noncontinuous: float, factor: float) -> dict:
    nonneg(i_continuous=i_continuous, i_noncontinuous=i_noncontinuous)
    positive(factor=factor)
    v = factor * i_continuous + i_noncontinuous
    return R(v, "A", [f"{g6(factor)} * {g6(i_continuous)} + {g6(i_noncontinuous)} = {g6(v)} A"])


@calc("required_table_ampacity", D, "Table ampacity needed after derating",
      "The ampacity a conductor must have in the code table so that, after temperature and bundling correction, it still carries the load.",
      "I_table >= I_required / (F_temp * F_adjustment * n_parallel)",
      [I("i_required", "num", "A", "required ampacity (e.g. from min_ampacity_continuous)"),
       I("temp_factor", "num", "-", "ambient temperature correction factor from the task's table", 1.0),
       I("adjust_factor", "num", "-", "conductor bundling / adjustment factor from the task's table", 1.0),
       I("parallel", "int", "-", "parallel conductors per phase", 1)],
      "A", "NEC 310.14 / 310.15 and IEC 60364-5-52 method", "conductor selection with correction factors",
      "use with select_from_table to pick the conductor; check the terminal temperature rating separately",
      ("ampacity", "derating", "correction factor", "conductor", "ambient temperature", "bundling"))
def required_table_ampacity(i_required: float, temp_factor: float, adjust_factor: float, parallel: int) -> dict:
    positive(i_required=i_required, temp_factor=temp_factor, adjust_factor=adjust_factor, parallel=parallel)
    v = i_required / (temp_factor * adjust_factor * parallel)
    return R(v, "A", [f"{g6(i_required)} / ({g6(temp_factor)} * {g6(adjust_factor)} * {g6(parallel)}) = {g6(v)} A"])


@calc("demand_load_sum", D, "Sum of loads with demand factors",
      "Total demand from a list of loads, each with its own demand factor.",
      "total = sum(load_i * demand_factor_i)",
      [I("loads", "list", "[[name, VA_or_W, demand_factor], ...]",
         "each load with its demand factor from the task's code article (1.0 for none)")],
      "same as loads", "NEC Article 220 style calculation", "service and feeder load calculations", "",
      ("demand", "load calculation", "service", "article 220", "panel schedule"))
def demand_load_sum(loads: list) -> dict:
    need(loads, "loads is empty")
    tot, lines = 0.0, []
    for row in loads:
        need(len(row) == 3, "each load must be [name, value, factor]")
        name, val, fac = row[0], float(row[1]), float(row[2])
        need(0 <= fac <= 1.0001, f"demand factor for {name} must be 0..1")
        tot += val * fac
        lines.append(f"{name}: {g6(val)} * {g6(fac)} = {g6(val * fac)}")
    return R(tot, "same as loads", lines + [f"total = {g6(tot)}"])


@calc("busbar_120_rule", D, "Busbar 120 percent rule for backfed sources",
      "Maximum backfed source breaker allowed on a busbar, and whether a proposed breaker passes.",
      "max source OCPD = factor * bus_rating - main_OCPD; pass if source OCPD <= that",
      [I("bus_a", "num", "A", "busbar rating"), I("main_a", "num", "A", "main overcurrent device rating"),
       I("source_ocpd_a", "num", "A", "proposed backfed source breaker (e.g. PV)"),
       I("factor", "num", "-", "busbar factor", 1.2)],
      "A", "NEC 705.12 (busbar 120 percent rule)",
      "solar and storage interconnection on a load-side panel",
      "section numbering and conditions differ between NEC 2017, 2020 and 2023: check the edition and which of the allowed methods "
      "(120 percent, main breaker derate, supply-side tap, sum of breakers) the task requires",
      ("solar", "pv", "interconnection", "busbar", "120 percent", "backfeed", "705"))
def busbar_120_rule(bus_a: float, main_a: float, source_ocpd_a: float, factor: float) -> dict:
    positive(bus_a=bus_a, main_a=main_a, source_ocpd_a=source_ocpd_a, factor=factor)
    allowed = factor * bus_a - main_a
    ok = source_ocpd_a <= allowed + 1e-9
    return R(allowed, "A", [f"{g6(factor)} * {g6(bus_a)} - {g6(main_a)} = {g6(allowed)} A", f"proposed {g6(source_ocpd_a)} A -> {'pass' if ok else 'FAIL'}"],
             [] if ok else [f"source breaker {g6(source_ocpd_a)} A exceeds the allowed {g6(allowed)} A"], passed=ok)


@calc("pv_string_voltage", D, "PV string maximum and operating voltage",
      "Cold open-circuit voltage and hot maximum-power voltage of a series string from module data and site temperatures.",
      "Voc_max = N Voc (1 + b (Tmin - 25)); Vmp_hot = N Vmp (1 + g (Tmax_cell - 25)); b, g in fraction per C",
      [I("n_series", "int", "-", "modules in series"), I("voc_stc", "num", "V", "module open-circuit voltage at STC"),
       I("tc_voc_pct_per_c", "num", "percent/C", "Voc temperature coefficient, negative e.g. -0.28"),
       I("t_min_c", "num", "C", "lowest expected ambient / design temperature"),
       I("vmp_stc", "num", "V", "module Vmp at STC (0 to skip)", 0.0),
       I("tc_vmp_pct_per_c", "num", "percent/C", "Vmp temperature coefficient (0 = use the Voc one)", 0.0),
       I("t_cell_max_c", "num", "C", "highest cell temperature", 70.0)],
      "V", "NEC 690.7 (temperature-corrected Voc); module datasheet coefficients",
      "inverter and conductor voltage limits, string length limits",
      "NEC 690.7 allows tables or the coefficient method; the task's required method and design temperature decide",
      ("pv", "solar", "string", "voc", "cold", "inverter", "690.7"))
def pv_string_voltage(n_series: int, voc_stc: float, tc_voc_pct_per_c: float, t_min_c: float, vmp_stc: float,
                      tc_vmp_pct_per_c: float, t_cell_max_c: float) -> dict:
    positive(n_series=n_series, voc_stc=voc_stc)
    need(tc_voc_pct_per_c <= 0, "Voc temperature coefficient is normally negative")
    voc = n_series * voc_stc * (1 + tc_voc_pct_per_c / 100.0 * (t_min_c - 25.0))
    out: dict = {}
    tr = [f"Voc_max = {n_series} * {g6(voc_stc)} * (1 + {g6(tc_voc_pct_per_c / 100)} * ({g6(t_min_c)} - 25)) = {g6(voc)} V"]
    if vmp_stc > 0:
        g = (tc_vmp_pct_per_c or tc_voc_pct_per_c) / 100.0
        vmp_hot = n_series * vmp_stc * (1 + g * (t_cell_max_c - 25.0))
        out["vmp_hot_v"] = vmp_hot
        tr.append(f"Vmp_hot = {g6(vmp_hot)} V")
    return R(voc, "V", tr, **out)


@calc("pv_circuit_current", D, "PV circuit maximum current and OCPD / conductor minimum",
      "Maximum PV source/output circuit current and the minimum conductor and OCPD ampacity (the 1.25 x 1.25 rule).",
      "I_max = Isc * n_strings * 1.25; I_min = I_max * 1.25",
      [I("isc_a", "num", "A", "module short-circuit current at STC"),
       I("parallel_strings", "int", "-", "strings in parallel in the circuit", 1),
       I("irradiance_factor", "num", "-", "NEC 690.8(A) factor", 1.25), I("continuous_factor", "num", "-", "NEC 690.8(B) factor", 1.25)],
      "A", "NEC 690.8(A) and 690.8(B)", "PV conductor and fuse / breaker sizing", "apply temperature and bundling correction afterwards (required_table_ampacity)",
      ("pv", "solar", "isc", "125 percent", "string fuse", "690.8", "conductor"))
def pv_circuit_current(isc_a: float, parallel_strings: int, irradiance_factor: float, continuous_factor: float) -> dict:
    positive(isc_a=isc_a, parallel_strings=parallel_strings)
    imax = isc_a * parallel_strings * irradiance_factor
    imin = imax * continuous_factor
    return R(imin, "A", [f"I_max = {g6(isc_a)} * {parallel_strings} * {g6(irradiance_factor)} = {g6(imax)} A",
                         f"I_min (OCPD and conductor) = {g6(imax)} * {g6(continuous_factor)} = {g6(imin)} A"], i_max_a=imax)


@calc("power_factor_correction", D, "Capacitor kvar to correct power factor",
      "Reactive power needed to raise power factor from one value to another.",
      "Qc = P (tan(acos(pf1)) - tan(acos(pf2)))",
      [I("p_kw", "num", "kW", "real power"), I("pf_existing", "num", "-", "existing power factor"),
       I("pf_target", "num", "-", "target power factor")],
      "kvar", "basic circuit theory", "capacitor bank sizing", "check harmonics and resonance for large banks",
      ("power factor", "capacitor", "kvar", "correction"))
def power_factor_correction(p_kw: float, pf_existing: float, pf_target: float) -> dict:
    positive(p_kw=p_kw, pf_existing=pf_existing, pf_target=pf_target)
    need(pf_existing <= 1 and pf_target <= 1 and pf_target >= pf_existing, "need pf_existing <= pf_target <= 1")
    q = p_kw * (math.tan(math.acos(pf_existing)) - math.tan(math.acos(pf_target)))
    return R(q, "kvar", [f"Qc = {g6(p_kw)} * ({g6(math.tan(math.acos(pf_existing)))} - {g6(math.tan(math.acos(pf_target)))}) = {g6(q)} kvar"])


@calc("cable_short_circuit_min_area", D, "Minimum conductor area to withstand a fault",
      "Smallest conductor cross-section that survives a short circuit of given current and duration.",
      "S >= I sqrt(t) / k; k from the insulation and material (the task's table)",
      [I("i_sc_a", "num", "A", "fault current"), I("t_s", "num", "s", "clearing time of the protective device"),
       I("k", "num", "A sqrt(s)/mm2", "material/insulation constant from the task's table")],
      "mm2", "IEC 60364-4-43 adiabatic equation (I^2 t = k^2 S^2); ICEA P-32-382 for US cable",
      "grounding conductor and cable fault withstand", "adiabatic: valid for fault durations up to about 5 s",
      ("short circuit", "withstand", "grounding conductor", "cable", "i2t", "adiabatic"))
def cable_short_circuit_min_area(i_sc_a: float, t_s: float, k: float) -> dict:
    positive(i_sc_a=i_sc_a, t_s=t_s, k=k)
    s = i_sc_a * math.sqrt(t_s) / k
    return R(s, "mm2", [f"S = {g6(i_sc_a)} * sqrt({g6(t_s)}) / {g6(k)} = {g6(s)} mm2"])
