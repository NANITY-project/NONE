"""Engine tests. Expected values are worked by hand or taken from textbook / ASHRAE / code figures, not from the code itself."""
import json
import math
import os
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from ple_harness.engines import CARDS, REGISTRY, EngineError, call, describe, output, require, search, value
from ple_harness.engines.tools import ENGINE_TOOL_NAMES, EngineTools
from ple_harness.params import ParamStore
from ple_harness.tools import Toolbox


def approx(x, rel=1e-3, abs_=1e-9):
    return pytest.approx(x, rel=rel, abs=abs_)


@pytest.fixture(autouse=True)
def engines_on(monkeypatch):
    """These tests are about the engines being on; the off switch has its own test."""
    monkeypatch.setenv("PLE_ENGINES", "1")


# ------------------------------------------------------------------ registry integrity
def test_every_card_reference_exists():
    missing = [(k.name, u) for k in CARDS.values() for u in k.uses if u not in REGISTRY]
    assert not missing


def test_every_calculator_documents_itself():
    for c in REGISTRY.values():
        assert c.summary and c.formula and c.source and c.unit, c.name
        assert c.inputs, c.name
        names = [i.name for i in c.inputs]
        assert len(names) == len(set(names)), c.name


def test_search_finds_the_right_thing():
    assert "voltage_drop" in search("voltage drop feeder")
    assert "manning_full_pipe" in search("manning pipe capacity")
    assert "psychro_state" in search("wet bulb dew point")
    assert "cad_drawing_verification" in search("verify dxf drawing")
    assert "disciplines" in search("")


def test_bad_calls_are_helpful_not_crashes():
    r = call("three_phase_curent", {})
    assert "did_you_mean" in r and "three_phase_current" in r["did_you_mean"]
    r = call("three_phase_current", {"p_w": 1000})
    assert "missing input 'v_ll'" in r["error"]
    r = call("three_phase_current", {"p_w": 1000, "v_ll": 480, "pff": 1})
    assert "did you mean 'pf'" in r["error"]
    assert "error" in call("three_phase_current", {"p_w": -5, "v_ll": 480})
    assert "error" in call("three_phase_current", {"p_w": "abc", "v_ll": 480})
    with pytest.raises(EngineError):
        value("three_phase_current", p_w=0, v_ll=480)


# ------------------------------------------------------------------ electrical
def test_currents():
    assert value("three_phase_current", p_w=100_000, v_ll=480) == approx(120.28, 1e-3)
    assert value("single_phase_current", p_w=1500, v=120, pf=1) == approx(12.5)
    assert value("transformer_full_load_current", kva=500, v=480, phases=3) == approx(601.4, 1e-3)


def test_transformer_fault_current_infinite_bus_and_with_source():
    assert value("transformer_fault_current", kva=500, v=480, z_pct=5) == approx(12028, 1e-3)
    # source 50 MVA adds 500/(1000*50)*100 = 1.0 percent: Z = 6 percent
    assert value("transformer_fault_current", kva=500, v=480, z_pct=5, source_sc_mva=50) == approx(601.4 / 0.06, 1e-3)


def test_voltage_drop_cmil_textbook():
    # 20 A, 100 ft one way, 12 AWG (6530 cmil), copper K = 12.9, single phase: 2*12.9*20*100/6530 = 7.903 V
    assert value("voltage_drop_cmil", current_a=20, length_ft=100, cmil=6530, v_nominal=120, phases=1) == approx(7.903, 1e-3)
    assert output("voltage_drop_cmil", "percent", current_a=20, length_ft=100, cmil=6530, v_nominal=120, phases=1) == approx(6.586, 1e-3)


def test_voltage_drop_resistive_and_impedance_agree_when_x_is_zero():
    vr = value("voltage_drop_resistive", material="cu", area_mm2=50, length_m=100, current_a=100, v_nominal=400, phases=3, temp_c=20)
    r_km = 0.017241 / 50 * 1000
    vi = value("voltage_drop_impedance", current_a=100, length_m=100, r_ohm_per_km=r_km, x_ohm_per_km=0, v_nominal=400, pf=1, phases=3)
    assert vr == approx(vi, 1e-6)
    assert vr == approx(math.sqrt(3) * 100 * 0.017241 * 100 / 50, 1e-6)


def test_continuous_load_and_derating():
    assert value("min_ampacity_continuous", i_continuous=40, i_noncontinuous=10) == 60
    assert value("required_table_ampacity", i_required=60, temp_factor=0.88, adjust_factor=0.8) == approx(60 / (0.88 * 0.8))


def test_select_from_table():
    rows = [["10 AWG", 35], ["8 AWG", 50], ["6 AWG", 65], ["4 AWG", 85]]
    assert value("select_from_table", rows=rows, required=60) == "6 AWG"
    assert value("select_from_table", rows=rows, required=65) == "6 AWG"        # equal passes
    assert value("select_from_table", rows=rows, required=65.01) == "4 AWG"
    assert "error" in call("select_from_table", {"rows": rows, "required": 200})
    assert value("select_from_table", rows=rows, required=60, mode="le") == "8 AWG"


def test_busbar_120_rule():
    r = require("busbar_120_rule", bus_a=200, main_a=150, source_ocpd_a=40)
    assert r["value"] == approx(90) and r["outputs"]["passed"] is True
    r = require("busbar_120_rule", bus_a=200, main_a=200, source_ocpd_a=45)
    assert r["value"] == approx(40) and r["outputs"]["passed"] is False and r["warnings"]


def test_pv():
    assert value("pv_string_voltage", n_series=10, voc_stc=40, tc_voc_pct_per_c=-0.28, t_min_c=-10) == approx(439.2)
    assert value("pv_circuit_current", isc_a=10, parallel_strings=2) == approx(10 * 2 * 1.25 * 1.25)


def test_power_factor_correction_and_pv_misc():
    assert value("power_factor_correction", p_kw=100, pf_existing=0.8, pf_target=0.95) == approx(42.13, 2e-3)
    assert value("cable_short_circuit_min_area", i_sc_a=10_000, t_s=0.25, k=143) == approx(10000 * 0.5 / 143)
    assert value("demand_load_sum", loads=[["a", 1000, 1.0], ["b", 2000, 0.5]]) == approx(2000)


# ------------------------------------------------------------------ mechanical
def test_water_properties_against_tables():
    assert value("water_properties", temp_c=20) == approx(998.2, 1e-3)
    assert value("water_properties", temp_c=4) == approx(999.97, 1e-4)
    assert output("water_properties", "mu_pa_s", temp_c=20) == approx(1.002e-3, 0.02)
    assert output("water_properties", "mu_pa_s", temp_c=60) == approx(4.66e-4, 0.03)


def test_saturation_pressure_against_ashrae():
    assert value("saturation_pressure", temp_c=20) == approx(2.339, 2e-3)
    assert value("saturation_pressure", temp_c=100) == approx(101.42, 2e-3)
    assert value("saturation_pressure", temp_c=0) == approx(0.6112, 3e-3)


def test_psychro_25c_50rh():
    r = require("psychro_state", t_db_c=25, rh_pct=50)
    assert r["value"] == approx(0.009873, 5e-3)
    assert r["outputs"]["h_kj_kg"] == approx(50.31, 3e-3)
    assert r["outputs"]["t_dp_c"] == approx(13.86, 0.01)
    assert r["outputs"]["t_wb_c"] == approx(17.84, 0.01)


def test_psychro_round_trip_between_inputs():
    base = require("psychro_state", t_db_c=30, rh_pct=60)
    via_w = require("psychro_state", t_db_c=30, w=base["value"])
    via_wb = require("psychro_state", t_db_c=30, t_wb_c=base["outputs"]["t_wb_c"])
    via_dp = require("psychro_state", t_db_c=30, t_dp_c=base["outputs"]["t_dp_c"])
    for r in (via_w, via_wb, via_dp):
        assert r["outputs"]["rh_pct"] == approx(60, 5e-3)
    assert "error" in call("psychro_state", {"t_db_c": 30})                       # none given
    assert "error" in call("psychro_state", {"t_db_c": 30, "rh_pct": 50, "w": 0.01})   # two given


def test_friction_factor_moody():
    assert value("friction_factor", re=1e5, rel_roughness=0.001) == approx(0.0222, 0.01)
    assert value("friction_factor", re=1000, rel_roughness=0.001) == approx(0.064)         # laminar 64/Re
    assert value("friction_factor", re=1e6, rel_roughness=0) == approx(0.0116, 0.02)         # smooth pipe


def test_pipe_pressure_drop_hand_check():
    # water 20 C, 0.1 m ID, 0.01 m3/s, 100 m, smooth: v = 1.273 m/s
    r = require("pipe_pressure_drop", flow_m3s=0.01, d_m=0.1, length_m=100, roughness_m=0, rho=998.2, mu=1.002e-3, k_minor=0, dz_m=0)
    v = 0.01 / (math.pi * 0.01 / 4)
    assert r["outputs"]["velocity_m_s"] == approx(v)
    re = 998.2 * v * 0.1 / 1.002e-3
    assert r["outputs"]["reynolds"] == approx(re)
    f = r["outputs"]["friction_factor"]
    assert r["value"] == approx(f * 100 / 0.1 * 998.2 * v * v / 2)
    # independent check: Prandtl smooth-pipe law 1/sqrt(f) = 2 log10(Re sqrt(f)) - 0.8
    assert 1 / math.sqrt(f) == approx(2 * math.log10(re * math.sqrt(f)) - 0.8, 1e-3)
    # elevation and minor losses add
    r2 = require("pipe_pressure_drop", flow_m3s=0.01, d_m=0.1, length_m=100, roughness_m=0, rho=998.2, mu=1.002e-3, k_minor=2, dz_m=3)
    assert r2["value"] - r["value"] == approx(2 * 998.2 * v * v / 2 + 998.2 * 9.80665 * 3, 1e-6)


def test_duct_pump_fan_affinity():
    assert value("duct_equivalent_diameter", a_m=0.4, b_m=0.2) == approx(1.30 * (0.08) ** 0.625 / (0.6) ** 0.25)
    assert value("pump_power", flow_m3s=0.01, head_m=20, eff=0.7) == approx(998.2 and 1000 * 9.80665 * 0.01 * 20 / 0.7)
    r = require("affinity_speed", n1=1000, n2=1200, q1=10, h1=20, p1=5)
    assert r["outputs"]["q2"] == approx(12) and r["outputs"]["h2"] == approx(28.8) and r["outputs"]["p2"] == approx(8.64)
    assert value("fan_power", flow_m3s=2, dp_pa=500, eff=0.6) == approx(1000 / 0.6)


def test_heat_flow_and_ip_rules():
    assert value("hvac_rules_ip", kind="sensible", flow=1000, delta=20) == approx(21600)
    assert value("hvac_rules_ip", kind="hydronic", flow=100, delta=10) == approx(500000)
    assert value("hvac_rules_ip", kind="total", flow=1000, delta=10) == approx(45000)
    q = value("sensible_heat_flow", flow_m3s=0.001, dt_k=5)
    assert q == approx(1000 * 0.001 * 4186 * 5)
    assert value("flow_for_heat", q_w=q, dt_k=5) == approx(0.001)


def test_conduction_and_lmtd():
    # R = 0.1/0.04 + 0.2/0.5 = 2.9; U = 0.3448; Q = 0.3448 * 10 * 20 = 68.97
    assert value("conduction_wall", layers=[[0.1, 0.04], [0.2, 0.5]], area_m2=10, dt_k=20) == approx(68.97, 1e-3)
    assert value("conduction_cylinder", r_inner_m=0.05, r_outer_m=0.075, k_w_mk=0.04, length_m=10, dt_k=50) == approx(2 * math.pi * 0.04 * 10 * 50 / math.log(1.5))
    assert value("lmtd", th_in=100, th_out=60, tc_in=20, tc_out=50) == approx(10 / math.log(1.25))
    assert "temperature cross" in call("lmtd", {"th_in": 100, "th_out": 30, "tc_in": 20, "tc_out": 110})["error"]   # cold outlet above hot inlet
    assert value("hx_effectiveness_ntu", ntu=2, cr=1) == approx(2 / 3)


def test_fire_correlations():
    assert value("fire_tsquared_hrr", t_s=120, growth="medium") == approx(0.01172 * 14400)
    assert value("heskestad_flame_height", q_kw=1000, d_m=1.0) == approx(0.235 * 1000 ** 0.4 - 1.02)
    r = require("plume_centerline_temp", q_kw=1000, d_m=1.0, z_m=4.0)
    z0 = 0.083 * 1000 ** 0.4 - 1.02
    assert r["value"] == approx(25 * 700 ** (2 / 3) * (4 - z0) ** (-5 / 3))
    assert require("plume_centerline_temp", q_kw=1000, d_m=1.0, z_m=1.0)["warnings"]     # inside the flame


# ------------------------------------------------------------------ structural
def test_wind():
    assert value("wind_kz", z=30, exposure="C") == approx(0.98, 5e-3)                     # ASCE 7 table value
    assert value("wind_kz", z=15, exposure="B") == approx(0.57, 0.02)
    assert value("wind_kz", z=60, exposure="D") == approx(1.31, 5e-3)                     # ASCE 7 Table 26.10-1, exposure D at 60 ft
    assert value("wind_velocity_pressure", v=115, kz=0.98, kd=0.85) == approx(0.00256 * 0.98 * 0.85 * 115 ** 2)
    r = require("wind_surface_pressure", q=25, gcp=-0.9, qi=25, gcpi=0.18)
    assert r["value"] == approx(-0.9 * 25 - 0.18 * 25)                                    # suction plus internal pressure governs
    assert r["outputs"]["p_internal_positive"] == approx(-0.9 * 25 - 0.18 * 25)
    assert r["outputs"]["p_internal_negative"] == approx(-0.9 * 25 + 0.18 * 25)


def test_snow_and_seismic():
    assert value("snow_flat_roof", pg=30, ce=1.0, ct=1.0) == approx(21.0)
    assert value("snow_flat_roof", pg=10, ce=1.0, ct=1.0) == approx(10.0)                  # minimum rule: Is * pg
    assert value("seismic_period_approx", hn=60, ct=0.028, x=0.8) == approx(0.028 * 60 ** 0.8)
    r = require("seismic_cs", sds=1.0, sd1=0.6, r=8, ie=1.0, t=0.5, tl=8)
    assert r["value"] == approx(0.125)                                                    # SDS/R governs: SD1/(T R) = 0.15
    r = require("seismic_cs", sds=1.0, sd1=0.6, r=8, ie=1.0, t=1.5, tl=8)
    assert r["value"] == approx(0.6 / (1.5 * 8))                                          # upper limit governs
    f = require("seismic_vertical_distribution", levels=[[100, 10], [100, 20]], v=30, t=0.3)
    assert f["outputs"]["forces"] == [approx(10), approx(20)] and f["outputs"]["story_shears"] == [approx(30), approx(20)]


def test_seismic_component_force_bounds():
    # Fp = 0.4*1*1.0*100/(2.5/1.5)*(1+2) = 72; bounds 0.3*1*1.5*100 = 45 and 1.6*1*1.5*100 = 240
    r = require("seismic_component_force", ap=1.0, sds=1.0, wp=100, rp=2.5, ip=1.5, z_over_h=1.0)
    assert r["value"] == approx(72)
    r = require("seismic_component_force", ap=1.0, sds=1.0, wp=100, rp=2.5, ip=1.5, z_over_h=0.0)
    assert r["value"] == approx(45)                                                       # lower bound governs (0.4*100/1.667 = 24)


def test_load_combinations():
    r = require("asce7_load_combinations", method="lrfd", d=100, l=50, s=30, w=-80)
    assert r["outputs"]["combinations"]["1.4D"] == approx(140)
    assert r["outputs"]["combinations"]["1.2D+1.6L+0.5S"] == approx(120 + 80 + 15)
    assert r["outputs"]["combinations"]["0.9D+1.0W"] == approx(90 - 80)
    assert r["outputs"]["minimum"] == approx(min(r["outputs"]["combinations"].values()))
    a = require("asce7_load_combinations", method="asd", d=100, l=50)
    assert a["outputs"]["combinations"]["D+L"] == approx(150)


def test_beams_and_sections():
    r = require("beam_formulas", case="ss_udl", load=10_000, length_m=6, e_pa=200e9, i_m4=1e-4)
    assert r["value"] == approx(45_000) and r["outputs"]["v_max_n"] == approx(30_000)
    assert r["outputs"]["deflection_m"] == approx(5 * 10_000 * 6 ** 4 / (384 * 200e9 * 1e-4))
    assert value("beam_formulas", case="cant_tip", load=1000, length_m=2, e_pa=200e9, i_m4=1e-5) == approx(2000)
    assert output("beam_formulas", "deflection_m", case="cant_tip", load=1000, length_m=2, e_pa=200e9, i_m4=1e-5) == approx(1000 * 8 / (3 * 2e6))
    # ss_point at midspan must equal the centre-load formula
    d_mid = output("beam_formulas", "deflection_m", case="ss_point", load=1000, length_m=4, e_pa=2e11, i_m4=1e-5, a_m=2)
    assert d_mid == approx(1000 * 64 / (48 * 2e6))
    s = require("section_properties", shape="rect", dims=[100, 200])
    assert s["outputs"]["i"] == approx(100 * 200 ** 3 / 12) and s["outputs"]["z_plastic"] == approx(100 * 200 ** 2 / 4)
    assert output("section_properties", "i", shape="circle", dims=[100]) == approx(math.pi * 100 ** 4 / 64)
    # a W-shape built up from plates: area and I about the strong axis
    i_sec = require("section_properties", shape="i_section", dims=[150, 10, 300, 6])
    assert i_sec["value"] == approx(2 * 150 * 10 + 280 * 6)
    assert value("euler_buckling", e_pa=200e9, i_m4=1e-6, length_m=3) == approx(math.pi ** 2 * 2e5 / 9)


def test_steel_and_connections():
    assert value("steel_flexure_plastic", fy_mpa=345, zx_mm3=1.2e6) == approx(0.9 * 345 * 1.2e6 / 1e6)
    assert value("steel_shear_web", fy_mpa=345, d_mm=400, tw_mm=10) == approx(0.6 * 345 * 4000 / 1000)
    t = require("steel_tension", fy_mpa=345, fu_mpa=450, ag_mm2=2000, ae_mm2=1600)
    assert t["value"] == approx(min(0.9 * 345 * 2, 0.75 * 450 * 1.6))
    assert value("fillet_weld_strength", a_mm=6, length_mm=100, fexx_mpa=482.6) == approx(92.13, 2e-3)
    assert value("fillet_weld_strength", a_mm=6, length_mm=100, fexx_mpa=482.6, theta_deg=90) == approx(92.13 * 1.5, 2e-3)
    assert value("bolt_shear_strength", fnv_mpa=372, d_mm=20, planes=1, n_bolts=4) == approx(0.75 * 372 * math.pi * 100 * 4 / 1000)


def test_concrete():
    r = require("rc_beam_flexure", as_mm2=1000, fy_mpa=420, fc_mpa=28, b_mm=300, d_mm=500)
    assert r["outputs"]["a_mm"] == approx(420000 / (0.85 * 28 * 300))
    assert r["outputs"]["mn_knm"] == approx(197.65, 2e-3) and r["value"] == approx(0.9 * 197.65, 2e-3)
    assert not r["warnings"]
    over = require("rc_beam_flexure", as_mm2=6000, fy_mpa=420, fc_mpa=28, b_mm=300, d_mm=500)
    assert over["warnings"]                                                               # not tension controlled
    assert value("rc_shear", fc_mpa=30, bw_mm=300, d_mm=500) == approx(0.75 * 0.17 * math.sqrt(30) * 300 * 500 / 1000)


def test_footing_and_diaphragm():
    r = require("spread_footing_pressure", p=1000, m=100, b_m=3, l_m=3)
    assert r["value"] == approx(1000 / 9 * (1 + 6 * 0.1 / 3)) and r["outputs"]["q_min_kpa"] == approx(1000 / 9 * (1 - 0.2))
    out = require("spread_footing_pressure", p=1000, m=700, b_m=3, l_m=3)                 # e = 0.7 m > B/6 = 0.5
    assert out["warnings"] and out["outputs"]["q_min_kpa"] == 0
    assert "error" in call("spread_footing_pressure", {"p": 100, "m": 400, "b_m": 3, "l_m": 3})   # e = 4 m: overturns
    d = require("diaphragm_shear_chord", w=500, span_l=60, depth_b=30)
    assert d["value"] == approx(500) and d["outputs"]["chord_force"] == approx(500 * 3600 / 240)


# ------------------------------------------------------------------ civil
def test_manning():
    q = value("manning_full_pipe", d=0.6, n=0.013, slope=0.005)
    assert q == approx(0.4342, 2e-3)
    assert value("manning_full_pipe", d=2.0, n=0.013, slope=0.005, units="ip") > 0
    # half-full pipe carries half the full-flow discharge exactly
    r = require("manning_circular_depth", q=q / 2, d=0.6, n=0.013, slope=0.005)
    assert r["outputs"]["y_over_d"] == approx(0.5, 1e-4)
    assert "error" in call("manning_circular_depth", {"q": q * 2, "d": 0.6, "n": 0.013, "slope": 0.005})


def test_manning_trapezoid_round_trip():
    r = require("manning_trapezoid_depth", q=2.0, b=1.5, z=2.0, n=0.03, slope=0.002)
    y, a = r["value"], r["outputs"]["area"]
    p = 1.5 + 2 * y * math.sqrt(5)
    assert (1 / 0.03) * a * (a / p) ** (2 / 3) * math.sqrt(0.002) == approx(2.0, 1e-6)
    assert value("critical_depth_rect", q=6, b=3) == approx((4 / 9.80665) ** (1 / 3))


def test_hydrology():
    assert value("rational_method", c=0.7, i=100, area=10) == approx(0.7 * 100 * 10 / 360)
    assert value("rational_method", c=0.9, i=4, area=5, units="ip") == approx(18.0)
    assert value("scs_runoff", p=3, cn=80) == approx(1.25)
    assert value("scs_runoff", p=0.4, cn=80) == 0.0                                       # below initial abstraction
    assert value("kirpich_tc", length=1000, slope=0.01) == approx(0.0195 * 1000 ** 0.77 * 0.01 ** -0.385)
    assert value("idf_intensity", a=1000, b=10, c=0.8, tc_min=20) == approx(1000 / 30 ** 0.8)
    assert value("orifice_flow", cd=0.6, area=0.01, head=2) == approx(0.6 * 0.01 * math.sqrt(2 * 9.80665 * 2))
    assert value("weir_rect", length=2, head=0.5) == approx(1.84 * 2 * 0.5 ** 1.5)
    assert value("slope_and_invert", z_up=100, length=50, z_down=99) == approx(0.02)
    assert value("slope_and_invert", z_up=100, length=50, slope=0.02) == approx(99)
    assert value("earthwork_average_end_area", sections=[[0, 10], [20, 30], [40, 20]]) == approx(20 * 20 + 20 * 25)


def test_geotechnical():
    assert value("soil_phase_relations", gs=2.7, e=0.8, s=1.0) == approx((2.7 + 0.8) * 9.81 / 1.8)
    r = require("effective_stress", layers=[[3, 17], [5, 19]], depth=6, water_depth=2)
    assert r["outputs"]["total_kpa"] == approx(3 * 17 + 3 * 19) and r["value"] == approx(108 - 9.81 * 4)
    assert value("consolidation_settlement", cc=0.3, h=4, e0=0.9, sigma0=100, dsigma=100) == approx(0.3 * 4 / 1.9 * math.log10(2))
    over = value("consolidation_settlement", cc=0.3, h=4, e0=0.9, sigma0=100, dsigma=100, cr=0.05, pc=150)
    assert over == approx(0.05 * 4 / 1.9 * math.log10(1.5) + 0.3 * 4 / 1.9 * math.log10(200 / 150))
    assert value("consolidation_time", u=0.5, h_dr=2, cv=1.0) == approx(math.pi / 4 * 0.25 * 4)
    assert value("immediate_settlement", q=100, b=2, nu=0.3, e=10000, iw=1.0) == approx(100 * 2 * 0.91 / 10000)


def test_bearing_capacity_vesic_phi30():
    r = require("bearing_capacity", c=0, phi_deg=30, gamma=18, b=1.0, df=1.0, gamma_above=18, fs=1.0)
    assert r["outputs"]["nq"] == approx(18.40, 2e-3) and r["outputs"]["nc"] == approx(30.14, 2e-3) and r["outputs"]["ngamma"] == approx(22.40, 2e-3)
    assert r["outputs"]["qult_kpa"] == approx(18 * 18.40 + 0.5 * 18 * 22.40, 3e-3)
    assert value("bearing_capacity", c=50, phi_deg=0, gamma=18, b=1, df=0, gamma_above=0, fs=1.0) == approx(50 * 5.14)


def test_earth_pressure_and_walls():
    r = require("rankine_earth_pressure", phi_deg=30, gamma=18, h=5)
    assert r["value"] == approx(75.0) and r["outputs"]["ka"] == approx(1 / 3) and r["outputs"]["kp"] == approx(3.0)
    assert value("rankine_earth_pressure", phi_deg=30, gamma=18, h=5, surcharge=10) == approx(75 + 10 / 3 * 5)
    w = require("wall_stability", v=200, h=60, m_resisting=400, m_overturning=150, b=2.5, delta_deg=25)
    assert w["outputs"]["fs_sliding"] == approx(200 * math.tan(math.radians(25)) / 60) and w["outputs"]["fs_overturning"] == approx(400 / 150)
    assert w["outputs"]["eccentricity_m"] == approx(1.25 - 250 / 200)
    p = require("peck_apparent_pressure_sand", phi_deg=30, gamma=18, h=6, strut_spacing=3)
    assert p["value"] == approx(0.65 / 3 * 18 * 6) and p["outputs"]["strut_load_kn"] == approx(0.65 / 3 * 18 * 6 * 6 * 3)


# ------------------------------------------------------------------ general
def test_general_helpers():
    r = require("capacity_margin", demand=80, capacity=100)
    assert r["value"] == approx(0.25) and r["outputs"]["passed"]
    assert not require("capacity_margin", demand=100, capacity=95)["outputs"]["passed"]
    assert value("interpolate", points=[[0, 0], [10, 100]], x=2.5) == approx(25)
    assert "outside" in call("interpolate", {"points": [[0, 0], [10, 100]], "x": 11})["error"]
    assert value("percent_difference", value=105, reference=100) == approx(5)
    assert value("unit_convert", value=100, from_unit="psi", to_unit="kPa") == approx(689.476, 1e-4)
    assert value("unit_convert", value=1, from_unit="ft", to_unit="mm") == approx(304.8)
    assert value("unit_convert", value=100, from_unit="gpm", to_unit="L/s") == approx(6.309, 1e-3)
    assert value("unit_convert", value=212, from_unit="degF", to_unit="degC") == approx(100, 1e-6)
    assert "error" in call("unit_convert", {"value": 1, "from_unit": "ft", "to_unit": "kPa"})
    t = require("tolerance_stack", items=[[10, 0.1, 0.1, 1], [4, 0.05, 0.05, -1]], required_min=6.0)
    assert t["value"] == approx(6) and t["outputs"]["worst_min"] == approx(5.85) and t["outputs"]["worst_max"] == approx(6.15)
    assert t["warnings"]                                                                   # 5.85 < 6.0 required


# ------------------------------------------------------------------ CAD engine
def test_dimension_check_reports_one_millimetre():
    r = require("dimension_check", items=[["width", 1200, 1200, 0], ["height", 2401, 2400, 0.5]])
    assert r["outputs"]["passed"] is False and r["value"] == approx(1.0)
    assert "height off by +1" in r["warnings"][0]
    assert require("dimension_check", items=[["w", 25.4, 25.0, 0]])["outputs"]["passed"] is False           # unit slip is visible
    assert require("dimension_check", items=[["w", 25.0, 25.0, 0]])["outputs"]["passed"] is True


def test_clearance_and_clash():
    a, b = [0, 0, 0, 1, 1, 1], [1.5, 0, 0, 2.5, 1, 1]
    r = require("clearance_check", box_a=a, box_b=b, required=0.25)
    assert r["value"] == approx(0.5) and r["outputs"]["passed"]
    assert not require("clearance_check", box_a=a, box_b=b, required=0.75)["outputs"]["passed"]
    ov = require("clearance_check", box_a=a, box_b=[0.5, 0.5, 0.5, 2, 2, 2])
    assert ov["outputs"]["overlap"] is True and ov["value"] == approx(-0.5)
    c = require("cylinder_clearance", a_start=[0, 0, 0], a_end=[10, 0, 0], a_radius=0.1, b_start=[0, 0.5, 0], b_end=[10, 0.5, 0], b_radius=0.1, required=0.25)
    assert c["value"] == approx(0.3) and c["outputs"]["passed"]
    # crossing pipes at different heights: distance is the vertical offset
    x = require("cylinder_clearance", a_start=[0, 0, 0], a_end=[10, 0, 0], a_radius=0.05, b_start=[5, -5, 0.4], b_end=[5, 5, 0.4], b_radius=0.05)
    assert x["value"] == approx(0.3)
    clash = require("cylinder_clearance", a_start=[0, 0, 0], a_end=[10, 0, 0], a_radius=0.2, b_start=[5, -5, 0.3], b_end=[5, 5, 0.3], b_radius=0.2)
    assert clash["outputs"]["clash"] is True


def test_run_clash_matrix_same_run_is_ignored():
    runs = [{"name": "chw", "radius": 0.1, "points": [[0, 0, 0], [5, 0, 0], [5, 5, 0]]},
            {"name": "duct", "radius": 0.2, "points": [[0, 1, 0.1], [5, 1, 0.1]]},
            {"name": "pipe2", "radius": 0.05, "points": [[0, 3, 2], [5, 3, 2]]}]
    r = require("run_clash_matrix", runs=runs, required=0.1)
    assert r["outputs"]["violations"] == 1 and "chw / duct" in r["warnings"][0]       # gap = 1 - 0.1 - 0.2 ... but duct z 0.1: vertical component too
    ok = require("run_clash_matrix", runs=runs[:1] + runs[2:], required=0.1)
    assert ok["outputs"]["passed"]


def test_polygons():
    sq = [[0, 0], [10, 0], [10, 5], [0, 5]]
    r = require("polygon_properties", points=sq)
    assert r["value"] == approx(50) and r["outputs"]["perimeter"] == approx(30) and r["outputs"]["centroid_x"] == approx(5)
    assert value("point_in_polygon", point=[5, 2], polygon=sq) is True
    assert value("point_in_polygon", point=[11, 2], polygon=sq) is False
    assert require("point_in_polygon", point=[10, 2], polygon=sq)["outputs"]["on_boundary"] is True
    assert value("point_to_polygon_distance", point=[12, 2], polygon=sq) == approx(2)
    assert value("point_to_polygon_distance", point=[5, 2], polygon=sq) == approx(2)       # 2 from the bottom edge


def test_misc_cad():
    assert require("hole_edge_spacing", d=20, spacing=55, edge=28)["outputs"]["passed"] is False      # spacing needs 60, edge needs 30
    assert require("hole_edge_spacing", d=20, spacing=60, edge=30)["outputs"]["passed"] is True
    assert value("slope_geometry", rise=1, run=12) == approx(math.degrees(math.atan(1 / 12)))
    assert output("slope_geometry", "percent", rise=1, run=12) == approx(8.333, 1e-3)
    assert value("travel_path_length", points=[[0, 0], [3, 4], [3, 10]]) == approx(11)


DXF = """0
SECTION
2
HEADER
9
$INSUNITS
70
4
0
ENDSEC
0
SECTION
2
ENTITIES
0
LINE
8
WALLS
10
0.0
20
0.0
30
0.0
11
100.0
21
0.0
31
0.0
0
CIRCLE
8
HOLES
10
50.0
20
50.0
30
0.0
40
12.5
0
LWPOLYLINE
8
WALLS
90
4
70
1
10
0.0
20
0.0
10
200.0
20
0.0
10
200.0
20
100.0
10
0.0
20
100.0
0
TEXT
8
NOTES
10
5.0
20
5.0
30
0.0
1
ROOM 101
0
ENDSEC
0
EOF
"""


def test_dxf_summary_and_measure(tmp_path):
    f = tmp_path / "d.dxf"
    f.write_text(DXF)
    s = require("dxf_summary", path=str(f))
    assert s["value"] == 4 and s["outputs"]["by_type"]["LINE"] == 1 and s["outputs"]["by_layer"]["WALLS"] == 2
    assert s["outputs"]["insunits"] == 4 and list(s["outputs"]["extents"]) == [0.0, 0.0, 200.0, 100.0]
    assert "ROOM 101" in s["outputs"]["texts"]
    ok = require("dxf_measure", path=str(f), expect=[["line", 100, 0.001], ["circle_d", 25, 0.001], ["polyline_area", 20000, 0.5]])
    assert ok["outputs"]["passed"] is True
    bad = require("dxf_measure", path=str(f), expect=[["line", 101, 0.5], ["circle_d", 24, 0.5]])
    assert bad["outputs"]["passed"] is False and "off by -1" in bad["warnings"][0]
    assert "error" in call("dxf_summary", {"path": str(tmp_path / "missing.dxf")})


def _write_box_stl(path: Path, x: float, y: float, z: float, ox: float = 0.0, open_face: bool = False) -> None:
    v = [(ox, 0, 0), (ox + x, 0, 0), (ox + x, y, 0), (ox, y, 0), (ox, 0, z), (ox + x, 0, z), (ox + x, y, z), (ox, y, z)]
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (2, 3, 7, 6), (1, 2, 6, 5), (3, 0, 4, 7)]
    tris = []
    for a, b, c, d in quads:
        tris += [(v[a], v[b], v[c]), (v[a], v[c], v[d])]
    if open_face:
        tris = tris[:-2]
    with path.open("wb") as f:
        f.write(b"\0" * 80 + struct.pack("<I", len(tris)))
        for t in tris:
            f.write(struct.pack("<3f", 0, 0, 0))
            for p in t:
                f.write(struct.pack("<3f", *p))
            f.write(b"\0\0")


def test_stl_and_mesh_clash(tmp_path):
    a, b, o = tmp_path / "a.stl", tmp_path / "b.stl", tmp_path / "open.stl"
    _write_box_stl(a, 10, 20, 30)
    _write_box_stl(b, 10, 20, 30, ox=12.5)
    _write_box_stl(o, 10, 20, 30, open_face=True)
    s = require("stl_summary", path=str(a), expect_size=[30, 10, 20])
    assert s["value"] == approx(6000) and s["outputs"]["watertight"] is True and s["outputs"]["passed"] is True
    wrong = require("stl_summary", path=str(a), expect_size=[30, 10, 21])
    assert wrong["outputs"]["passed"] is False
    assert require("stl_summary", path=str(o))["outputs"]["watertight"] is False
    g = require("mesh_clash_aabb", path_a=str(a), path_b=str(b), required=2.0)
    assert g["value"] == approx(2.5) and g["outputs"]["passed"] is True
    assert require("mesh_clash_aabb", path_a=str(a), path_b=str(b), required=3.0)["outputs"]["passed"] is False


# ------------------------------------------------------------------ tool wiring
def test_engine_tools_dispatch(tmp_path):
    t = EngineTools()
    assert {s["name"] for s in t.specs()} == ENGINE_TOOL_NAMES
    assert "three_phase_current" in t.run("engine_search", {"query": "three phase current"})
    out = t.run("engine_call", {"name": "three_phase_current", "args_json": json.dumps({"p_w": 100000, "v_ll": 480})})
    assert "120.28" in out and "steps:" in out
    assert t.run("engine_call", {"name": "three_phase_current", "args_json": "{not json"}).startswith("ERROR")
    assert t.run("engine_call", {"name": "nope", "args_json": "{}"}).startswith("ERROR: unknown calculator")
    assert "steps:" in t.run("engine_call", {"name": "elec_feeder_sizing", "args_json": "{}"})      # a card name returns the card


def test_engine_tools_off_switch(monkeypatch):
    monkeypatch.setenv("PLE_ENGINES", "0")
    t = EngineTools()
    assert t.specs() == []
    assert "switched off" in t.run("engine_search", {"query": "x"})


def test_toolbox_exposes_engines_and_resolves_files(tmp_path):
    params = ParamStore(tmp_path / "params.json")
    tb = Toolbox(tmp_path, params)
    names = {s["name"] for s in tb.specs()}
    assert {"bash", "engine_search", "engine_call"} <= names
    (tmp_path / "d.dxf").write_text(DXF)
    out = tb.run("engine_call", {"name": "dxf_summary", "args_json": json.dumps({"path": "d.dxf"})})
    assert "ROOM 101" in out and "dxf_summary: 4 entities" in out
    assert tb.run("engine_call", {"name": "dxf_summary", "args_json": json.dumps({"path": "../../etc/passwd"})}).startswith("ERROR")


def test_verifier_can_import_engines(tmp_path):
    from ple_harness.tester import run_verifier
    script = tmp_path / "v.py"
    script.write_text(
        "import sys, os, json\n"
        "sys.path.insert(0, os.environ['PLE_HARNESS_ROOT'])\n"
        "from ple_harness.engines import value\n"
        "i = value('three_phase_current', p_w=100000, v_ll=480)\n"
        "print(json.dumps({'passed': abs(i - 120.28) < 0.05, 'margin': 0.1, 'detail': f'I={i:.2f}'}))\n")
    r = run_verifier(script, tmp_path, tmp_path / "params.json", 20)
    assert r.passed and r.verified and "120.28" in r.detail


def test_prompts_mention_engines_only_when_enabled(monkeypatch):
    import importlib
    from ple_harness import instructions
    try:
        on = importlib.reload(instructions)                 # PLE_ENGINES=1 from the autouse fixture
        assert "engine_call" in on.WRITER_SYSTEM and "PLE_HARNESS_ROOT" in on.TESTER_SYSTEM and "PLE_HARNESS_ROOT" in on.TESTER_REMOTE_SYSTEM
        monkeypatch.setenv("PLE_ENGINES", "0")
        off = importlib.reload(instructions)
        assert "engine_call" not in off.WRITER_SYSTEM and "PLE_HARNESS_ROOT" not in off.TESTER_SYSTEM
    finally:
        monkeypatch.undo()
        importlib.reload(instructions)
