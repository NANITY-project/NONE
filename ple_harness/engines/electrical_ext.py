"""Electrical additions: raceway fill, tray width, UPS battery sizing, motor-start voltage dip, transformer kVA.

Fill limits, spacing rules, battery factors and standard sizes are inputs from the task's documents; nothing is stored here.
"""
from __future__ import annotations

import math

from .core import I, R, calc, g6, need, nonneg, positive

D = "electrical"


def _cable_rows(cables: list) -> list[tuple[float, float]]:
    need(cables, "cables is empty")
    rows = []
    for row in cables:
        need(len(row) == 2, "each cable group must be [count, outside_diameter]")
        n, od = float(row[0]), float(row[1])
        need(n >= 1 and n == int(n), "count must be a whole number >= 1")
        positive(outside_diameter=od)
        rows.append((n, od))
    return rows


@calc("conduit_fill", D, "Conduit or raceway fill percentage",
      "Total cable cross-section as a fraction of the raceway's internal area, checked against a fill limit.",
      "fill = sum(n_i pi d_i^2 / 4) / A_raceway; pass if fill <= limit",
      [I("cables", "list", "[[count, outside_diameter], ...]", "groups of identical cables with their OUTSIDE diameter incl. insulation/jacket"),
       I("raceway_area", "num", "same length unit squared", "internal cross-sectional area of the conduit, duct or sleeve"),
       I("max_fill", "num", "-", "allowed fill fraction from the task (e.g. 0.40 for three or more cables)", 0.40, lo=0.05, hi=1.0)],
      "-", "raceway fill rule (NEC Chapter 9 Table 1 form)", "conduit, duct bank and sleeve sizing",
      "the limit depends on the number of conductors and the raceway type; use the task's table for conductor areas and raceway areas; "
      "diameters and area must use the same length unit",
      ("conduit fill", "raceway", "duct", "fill", "cable area", "sleeve"))
def conduit_fill(cables: list, raceway_area: float, max_fill: float) -> dict:
    positive(raceway_area=raceway_area)
    rows = _cable_rows(cables)
    area = sum(n * math.pi * d * d / 4 for n, d in rows)
    fill = area / raceway_area
    return R(fill, "-", [f"cable area = {g6(area)}; fill = {g6(fill)} vs limit {g6(max_fill)}"], cable_area=area,
             passed=fill <= max_fill, utilisation=fill / max_fill)


@calc("tray_width_required", D, "Cable tray width for single-layer cables",
      "Width needed for cables laid in a single layer: sum of cable diameters plus gaps.",
      "W_required = sum(n_i d_i) + gap (N - 1)",
      [I("cables", "list", "[[count, outside_diameter], ...]", "groups of identical cables with their outside diameter"),
       I("gap", "num", "same length unit", "required air gap between adjacent cables (0 if none)", 0.0),
       I("tray_width", "num", "same length unit", "available inside width (0 = do not check)", 0.0)],
      "length", "single-layer cable tray fill rule (NEC 392.22 form)", "tray width checks for power and control cables",
      "multi-layer fill, ladder spacing for large single conductors, and the allowed cable types come from the task's rules; "
      "this covers the single-layer width rule only",
      ("cable tray", "tray width", "single layer", "ladder tray", "cable diameters"))
def tray_width_required(cables: list, gap: float, tray_width: float) -> dict:
    nonneg(gap=gap, tray_width=tray_width)
    rows = _cable_rows(cables)
    count = sum(n for n, _ in rows)
    width = sum(n * d for n, d in rows) + gap * (count - 1)
    out = dict(cable_count=int(count))
    if tray_width > 0:
        out.update(passed=width <= tray_width, utilisation=width / tray_width)
    return R(width, "length", [f"{int(count)} cables; width required = {g6(width)}"], **out)


@calc("ups_battery_sizing", D, "UPS battery capacity for a runtime",
      "Battery amp-hours (and energy) needed to carry a load for a runtime through an inverter.",
      "E = P t / eff_inv; Ah = E / (V_dc DoD) x aging x temperature x margin",
      [I("load_w", "num", "W", "load the UPS carries"), I("runtime_h", "num", "h", "required autonomy"),
       I("v_dc", "num", "V", "battery string DC voltage"), I("inverter_eff", "num", "-", "inverter efficiency", lo=0.5, hi=1.0),
       I("dod", "num", "-", "usable depth of discharge", lo=0.1, hi=1.0),
       I("aging", "num", "-", "aging factor (1.25 for end-of-life capacity 80 percent)", 1.0, lo=1.0, hi=2.0),
       I("temp_factor", "num", "-", "temperature correction multiplier (>= 1 for cold rooms)", 1.0, lo=1.0, hi=2.0),
       I("margin", "num", "-", "design margin multiplier", 1.0, lo=1.0, hi=2.0)],
      "Ah", "battery energy balance (IEEE 485 style factors applied as multipliers)", "UPS and DC-system battery sizing",
      "constant-power discharge and capacity-versus-rate (Peukert) effects change the answer; use the manufacturer's constant-power table "
      "from the task when one is given",
      ("ups", "battery", "amp hour", "autonomy", "runtime", "dc system", "backup"))
def ups_battery_sizing(load_w: float, runtime_h: float, v_dc: float, inverter_eff: float, dod: float, aging: float,
                       temp_factor: float, margin: float) -> dict:
    positive(load_w=load_w, runtime_h=runtime_h, v_dc=v_dc, inverter_eff=inverter_eff, dod=dod)
    e_wh = load_w * runtime_h / inverter_eff
    ah = e_wh / (v_dc * dod) * aging * temp_factor * margin
    return R(ah, "Ah", [f"E = {g6(e_wh)} Wh; Ah = {g6(ah)}"], energy_wh=e_wh, installed_kwh=ah * v_dc / 1000)


@calc("motor_start_voltage_dip", D, "Voltage dip at the source when a motor starts",
      "Approximate voltage dip from locked-rotor kVA against the available short-circuit kVA.",
      "S_start = sqrt(3) V I_start / 1000 (three-phase) or V I_start / 1000 (single-phase); dip = S_start / (S_start + S_sc)",
      [I("v_ll", "num", "V", "supply voltage (line-to-line for three-phase)"), I("i_start_a", "num", "A", "locked-rotor or starting current"),
       I("phases", "int", "-", "1 or 3", 3), I("short_circuit_kva", "num", "kVA", "available short-circuit kVA at the point of connection")],
      "%", "voltage regulation by the kVA ratio method", "check starting dips against flicker and contactor limits",
      "ignores power factor of the start current and the source X/R; a reduced-voltage or VFD start needs the reduced starting current",
      ("motor start", "voltage dip", "locked rotor", "flicker", "starting current", "voltage drop"))
def motor_start_voltage_dip(v_ll: float, i_start_a: float, phases: int, short_circuit_kva: float) -> dict:
    positive(v_ll=v_ll, i_start_a=i_start_a, short_circuit_kva=short_circuit_kva)
    need(phases in (1, 3), "phases must be 1 or 3")
    s = (math.sqrt(3) if phases == 3 else 1.0) * v_ll * i_start_a / 1000.0
    dip = s / (s + short_circuit_kva)
    return R(dip * 100, "%", [f"S_start = {g6(s)} kVA; dip = {g6(dip * 100)} %"], start_kva=s, voltage_pu=1 - dip)


@calc("kva_required", D, "Transformer or generator kVA from a kW load",
      "Required kVA from real power, power factor, spare capacity and the allowed loading.",
      "kVA = kW / pf x (1 + spare) / max_loading",
      [I("p_kw", "num", "kW", "demand load"), I("pf", "num", "-", "load power factor", lo=0.3, hi=1.0),
       I("spare", "num", "-", "spare or growth fraction (0.25 for 25 percent)", 0.0, lo=0, hi=1.0),
       I("max_loading", "num", "-", "maximum allowed loading fraction of the rating (1.0 = nameplate)", 1.0, lo=0.3, hi=1.0)],
      "kVA", "definition", "first step before picking a standard size with select_from_table",
      "the task's demand factors, growth allowance and any derating for altitude or ambient apply first",
      ("transformer sizing", "kva", "generator", "spare capacity", "growth"))
def kva_required(p_kw: float, pf: float, spare: float, max_loading: float) -> dict:
    positive(p_kw=p_kw, pf=pf, max_loading=max_loading)
    nonneg(spare=spare)
    kva = p_kw / pf * (1 + spare) / max_loading
    return R(kva, "kVA", [f"kVA = {g6(p_kw)} / {g6(pf)} x {g6(1 + spare)} / {g6(max_loading)} = {g6(kva)}"])
