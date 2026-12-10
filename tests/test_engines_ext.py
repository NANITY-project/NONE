"""Model-free tests for the extended calculators.

Expected values are worked by hand (arithmetic written in the comments) or are well-known published figures, never copied from
the code. Property tests check identities that must hold whatever the numbers are.
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from ple_harness.engines import CARDS, REGISTRY, call, search, value

NEW = ["life_cycle_cost", "annual_energy_cost", "cost_estimate", "poly_fit_quadratic", "cooling_tower_performance",
       "system_curve_from_point", "pump_operating_point", "hazen_williams_headloss", "pressure_vessel_shell_thickness",
       "pipe_wall_thickness_b31_3", "tank_shell_thickness_api650", "cop_convert", "conduit_fill", "tray_width_required",
       "ups_battery_sizing", "motor_start_voltage_dip", "kva_required", "stopping_sight_distance", "vertical_curve",
       "horizontal_curve", "min_curve_radius", "detention_storage_rational", "stage_storage_volume", "channel_shear_stress",
       "snow_drift", "steel_compression_aisc", "rc_column_axial_max", "diaphragm_deflection"]
NEW_CARDS = ["lifecycle_cost_comparison", "mech_pressure_equipment_thickness", "mech_pump_selection", "civil_roadway_geometry",
             "civil_detention_sizing", "struct_roof_snow_drift", "struct_deck_diaphragm", "elec_raceway_and_backup"]


def ok(name, **kw):
    res = call(name, kw)
    assert "error" not in res, res
    return res


def err(name, **kw):
    res = call(name, kw)
    assert "error" in res, f"{name} accepted bad input: {res}"
    return res["error"]


# ------------------------------------------------------------------ registry
def test_new_calculators_and_cards_are_registered():
    assert all(n in REGISTRY for n in NEW)
    assert all(n in CARDS for n in NEW_CARDS)
    for n in NEW:
        c = REGISTRY[n]
        assert c.summary and c.formula and c.source and c.caveats, n


def test_new_calculators_are_found_by_plain_questions():
    assert "snow_drift" in search("snow drift at a parapet")
    assert "cooling_tower_performance" in search("cooling tower makeup water evaporation")
    assert "tank_shell_thickness_api650" in search("storage tank shell thickness")
    assert "pump_operating_point" in search("pump curve system curve operating point")
    assert "vertical_curve" in search("vertical curve k value")
    assert "life_cycle_cost" in search("present value life cycle cost")
    assert "diaphragm_deflection" in search("roof deck diaphragm deflection g prime")


# ------------------------------------------------------------------ cost
def test_life_cycle_cost_hand_values():
    # annuity factor 10 %, 3 yr = 2.486852 -> 24 868.52; 20000/1.21 = 16 528.93; 5000/1.331 = 3 756.57
    r = ok("life_cycle_cost", capital=100000, annual_cost=10000, years=3, discount_rate=0.10)
    assert r["value"] == pytest.approx(124868.52, rel=1e-6)
    assert r["outputs"]["equivalent_annual_cost"] == pytest.approx(124868.52 * 0.1 / (1 - 1.1 ** -3), rel=1e-9)
    r = ok("life_cycle_cost", capital=100000, annual_cost=10000, years=3, discount_rate=0.10, replacements=[[2, 20000]], salvage=5000)
    assert r["value"] == pytest.approx(124868.52 + 16528.93 - 3756.57, abs=0.05)


def test_life_cycle_cost_identities():
    # zero rates: simple sum; escalation equal to discount rate: every year is worth the first year's cost
    assert value("life_cycle_cost", capital=50, annual_cost=10, years=7, discount_rate=0.0) == pytest.approx(120)
    assert value("life_cycle_cost", capital=0, annual_cost=10, years=7, discount_rate=0.06, escalation=0.06) == pytest.approx(70)
    # not escalating the first payment shifts every term by one year of escalation
    a = value("life_cycle_cost", capital=0, annual_cost=10, years=5, discount_rate=0.05, escalation=0.03)
    b = value("life_cycle_cost", capital=0, annual_cost=10, years=5, discount_rate=0.05, escalation=0.03, first_payment_escalated=False)
    assert a == pytest.approx(b * 1.03)


def test_life_cycle_cost_flags_a_percent_given_as_a_number():
    r = ok("life_cycle_cost", capital=1, annual_cost=1, years=5, discount_rate=5)
    assert any("plausible range" in w for w in r["warnings"])
    err("life_cycle_cost", capital=1, annual_cost=1, years=5, discount_rate=0.05, replacements=[[9, 5]])


def test_energy_cost_and_estimate():
    r = ok("annual_energy_cost", power_kw=50, hours=4000, rate_per_kwh=0.12, load_factor=0.8)   # 50 x 4000 x 0.8 = 160 000 kWh
    assert r["value"] == pytest.approx(19200) and r["outputs"]["energy_kwh"] == pytest.approx(160000)
    assert value("cost_estimate", items=[[100, 25], ["pipe", 10, 300]], markups=[0.1, 0.05]) == pytest.approx(6325)         # 5500 x 1.15
    assert value("cost_estimate", items=[[100, 25], [10, 300]], markups=[0.1, 0.05], compound=True) == pytest.approx(6352.5)  # 5500 x 1.1 x 1.05
    assert "fractions" in err("cost_estimate", items=[[1, 1]], markups=[10])


def test_quadratic_fit_through_a_known_parabola():
    pts = [[0, 2], [2, 6], [4, 6]]                                  # y = 2 + 3x - 0.5 x^2
    r = ok("poly_fit_quadratic", points=pts, x_eval=3)
    assert r["value"] == pytest.approx(6.5)
    assert (r["outputs"]["a0"], r["outputs"]["a1"], r["outputs"]["a2"]) == pytest.approx((2, 3, -0.5))
    assert ok("poly_fit_quadratic", points=pts, x_eval=9)["warnings"]
    err("poly_fit_quadratic", points=[[1, 1], [1, 2], [3, 4]], x_eval=2)


# ------------------------------------------------------------------ mechanical
def test_cooling_tower_water_balance():
    r = ok("cooling_tower_performance", flow_m3s=0.1, t_hot_c=35, t_cold_c=30, t_wb_c=25.6, cycles=4)
    o = r["outputs"]
    assert r["value"] == pytest.approx(0.1 * 995 * 4.18 * 5)         # 2079.55 kW
    assert o["approach_k"] == pytest.approx(4.4) and o["range_k"] == pytest.approx(5)
    assert o["evaporation_kg_s"] == pytest.approx(2079.55 / 2430, rel=1e-6)
    assert o["makeup_kg_s"] == pytest.approx(o["evaporation_kg_s"] * 4 / 3)          # E C / (C - 1)
    assert o["blowdown_kg_s"] == pytest.approx(o["evaporation_kg_s"] / 3)
    d = ok("cooling_tower_performance", flow_m3s=0.1, t_hot_c=35, t_cold_c=30, t_wb_c=25.6, cycles=4, drift_frac=0.001)["outputs"]
    assert d["makeup_kg_s"] == pytest.approx(d["evaporation_kg_s"] * 4 / 3)          # drift moves water from blowdown to drift, make-up unchanged
    assert "wet-bulb" in err("cooling_tower_performance", flow_m3s=0.1, t_hot_c=35, t_cold_c=30, t_wb_c=31, cycles=4)


def test_pump_operating_point_hand_case_and_property():
    r = ok("pump_operating_point", a0=40, a1=0, a2=-2000, h_static_m=10, k_sys=1000, eff=0.7)
    assert r["value"] == pytest.approx(0.1) and r["outputs"]["head_m"] == pytest.approx(20)
    assert r["outputs"]["power_w"] == pytest.approx(1000 * 9.80665 * 0.1 * 20 / 0.7)
    for a0, a1, a2, hs, k in [(35, -50, -3000, 5, 800), (60, 10, -900, 20, 4000), (25, 0, -100, 0, 50)]:
        res = ok("pump_operating_point", a0=a0, a1=a1, a2=a2, h_static_m=hs, k_sys=k)
        q, h = res["value"], res["outputs"]["head_m"]
        assert a0 + a1 * q + a2 * q * q == pytest.approx(h, rel=1e-9)             # on the pump curve
        assert hs + k * q * q == pytest.approx(h, rel=1e-9)                       # and on the system curve
    assert "static head" in err("pump_operating_point", a0=10, a1=0, a2=-100, h_static_m=12, k_sys=10)
    assert value("system_curve_from_point", h_dynamic_m=8, q_m3s=0.04) == pytest.approx(5000)


def test_hazen_williams_hand_value_and_unit_systems_agree():
    # NFPA form: 100 gpm in 4.026 in pipe, C 120 -> 0.003655 psi/ft
    assert value("hazen_williams_headloss", q=100, d=4.026, length=1, c=120, units="ip") == pytest.approx(0.003655, rel=2e-3)
    si = ok("hazen_williams_headloss", q=0.05, d=0.2, length=100, c=120, units="si")
    ip = ok("hazen_williams_headloss", q=0.05 * 15850.32, d=0.2 / 0.0254, length=100 / 0.3048, c=120, units="ip")
    assert si["value"] * 1.42233 == pytest.approx(ip["value"], rel=0.03)       # 1 m of water = 1.42233 psi; the two constants differ slightly
    assert si["outputs"]["velocity"] == pytest.approx(4 * 0.05 / (math.pi * 0.04))
    assert ip["outputs"]["velocity"] == pytest.approx(si["outputs"]["velocity"] / 0.3048, rel=1e-3)


def test_pressure_vessel_thickness_all_three_forms():
    base = dict(p=1.5, r=1000, s=138, e=0.85)                               # S E = 117.3 MPa
    assert value("pressure_vessel_shell_thickness", **base, ca=3) == pytest.approx(1500 / (117.3 - 0.9) + 3)           # hoop 12.887 + 3
    assert value("pressure_vessel_shell_thickness", **base, kind="longitudinal") == pytest.approx(1500 / (2 * 117.3 + 0.6))   # 6.378
    assert value("pressure_vessel_shell_thickness", **base, kind="sphere") == pytest.approx(1500 / (2 * 117.3 - 0.3))        # 6.402
    hoop = value("pressure_vessel_shell_thickness", **base)
    assert hoop == pytest.approx(2 * value("pressure_vessel_shell_thickness", **base, kind="longitudinal"), rel=0.03)    # hoop about twice longitudinal
    assert ok("pressure_vessel_shell_thickness", p=60, r=1000, s=138, e=1.0)["warnings"]                                # P > 0.385 SE
    assert "too high" in err("pressure_vessel_shell_thickness", p=120, r=1000, s=138, e=0.5)       # S E = 69 < 0.6 P = 72: no thin-wall answer exists
    err("pressure_vessel_shell_thickness", **base, kind="cube")


def test_pipe_thickness_b31_3():
    r = ok("pipe_wall_thickness_b31_3", p=5, d_out=219.1, s=137.9, c=1.5)
    assert r["outputs"]["t_pressure"] == pytest.approx(5 * 219.1 / (2 * (137.9 + 2.0)))      # 3.9153
    assert r["value"] == pytest.approx((3.9153 + 1.5) / 0.875, rel=1e-4)
    assert ok("pipe_wall_thickness_b31_3", p=60, d_out=100, s=100)["warnings"]               # t >= D/6


def test_tank_shell_thickness_api650():
    r = ok("tank_shell_thickness_api650", d=20, h=12, g=1.0, sd=160, st=171, ca=1.5)
    assert r["outputs"]["t_design"] == pytest.approx(4.9 * 20 * 11.7 / 160 + 1.5)            # 8.666 mm
    assert r["outputs"]["t_test"] == pytest.approx(4.9 * 20 * 11.7 / 171)                    # 6.705 mm
    assert r["value"] == pytest.approx(8.66625)
    ip = ok("tank_shell_thickness_api650", d=60, h=40, g=0.9, sd=23200, st=24900, ca=0.0625, units="ip")
    assert ip["outputs"]["t_design"] == pytest.approx(2.6 * 60 * 39 * 0.9 / 23200 + 0.0625)  # 0.2985 in
    # a metric and a US run of the same tank agree to within the 0.3 m vs 1 ft constant (0.5 percent), corrosion allowance off
    si = value("tank_shell_thickness_api650", d=20, h=12, g=1.0, sd=160, st=171)
    us = value("tank_shell_thickness_api650", d=20 / 0.3048, h=12 / 0.3048, g=1.0, sd=160 * 145.0377, st=171 * 145.0377, units="ip")
    assert si == pytest.approx(us * 25.4, rel=0.015)
    assert ok("tank_shell_thickness_api650", d=70, h=10, g=1, sd=160, st=171)["warnings"]
    err("tank_shell_thickness_api650", d=20, h=0.2, g=1, sd=160, st=171)
    # deeper courses are thicker
    assert value("tank_shell_thickness_api650", d=20, h=15, g=1, sd=160, st=171) > value("tank_shell_thickness_api650", d=20, h=10, g=1, sd=160, st=171)


def test_efficiency_conversions_round_trip():
    r = ok("cop_convert", value=0.6, kind="kw_per_ton")          # 3.51685 / 0.6
    assert r["value"] == pytest.approx(5.86142, rel=1e-5) and r["outputs"]["eer"] == pytest.approx(20.0, rel=1e-4)
    assert value("cop_convert", value=20.0, kind="eer") == pytest.approx(5.8614, rel=1e-3)
    assert value("cop_convert", value=5.86142, kind="cop") == pytest.approx(5.86142)


# ------------------------------------------------------------------ electrical
def test_conduit_fill_and_tray_width():
    r = ok("conduit_fill", cables=[[3, 20]], raceway_area=3000)            # 3 pi 100 = 942.48 -> 31.4 %
    assert r["value"] == pytest.approx(0.314159, rel=1e-5) and r["outputs"]["passed"] is True
    assert ok("conduit_fill", cables=[[6, 20]], raceway_area=3000)["outputs"]["passed"] is False       # 62.8 %
    r = ok("tray_width_required", cables=[[4, 30], [2, 50]], gap=10, tray_width=300)                   # 120 + 100 + 5 x 10
    assert r["value"] == pytest.approx(270) and r["outputs"]["utilisation"] == pytest.approx(0.9)
    assert ok("tray_width_required", cables=[[10, 30]], tray_width=250)["outputs"]["passed"] is False
    err("conduit_fill", cables=[[0, 20]], raceway_area=3000)
    err("tray_width_required", cables=[[2.5, 20]])


def test_ups_battery_motor_start_and_kva():
    assert value("ups_battery_sizing", load_w=10000, runtime_h=0.25, v_dc=240, inverter_eff=0.95, dod=0.8, aging=1.25, temp_factor=1.1) \
        == pytest.approx(10000 * 0.25 / 0.95 / (240 * 0.8) * 1.25 * 1.1)         # 18.846 Ah
    r = ok("motor_start_voltage_dip", v_ll=480, i_start_a=600, short_circuit_kva=25000)
    s = math.sqrt(3) * 480 * 600 / 1000                                          # 498.83 kVA
    assert r["outputs"]["start_kva"] == pytest.approx(s) and r["value"] == pytest.approx(100 * s / (s + 25000))
    weak = value("motor_start_voltage_dip", v_ll=480, i_start_a=600, short_circuit_kva=2500)                      # 498.83 / (498.83 + 2500)
    assert weak == pytest.approx(100 * s / (s + 2500)) and weak > r["value"]                                       # a weaker source dips more
    assert value("motor_start_voltage_dip", v_ll=230, i_start_a=100, phases=1, short_circuit_kva=1000) == pytest.approx(100 * 23 / (23 + 1000))
    assert value("kva_required", p_kw=400, pf=0.9, spare=0.25, max_loading=0.8) == pytest.approx(694.444, rel=1e-5)
    err("motor_start_voltage_dip", v_ll=480, i_start_a=600, phases=2, short_circuit_kva=25000)


# ------------------------------------------------------------------ civil
def test_stopping_sight_distance_matches_published_table():
    assert value("stopping_sight_distance", v=80, t_react=2.5) == pytest.approx(128.3, abs=0.1)          # AASHTO metric table: 130 m
    assert value("stopping_sight_distance", v=50, t_react=2.5, units="ip") == pytest.approx(423.3, abs=0.1)   # AASHTO US table: 425 ft
    level = value("stopping_sight_distance", v=80, t_react=2.5)
    assert value("stopping_sight_distance", v=80, t_react=2.5, grade=-0.06) > level > value("stopping_sight_distance", v=80, t_react=2.5, grade=0.06)
    assert "steep" in err("stopping_sight_distance", v=80, grade=-0.5)


def test_vertical_curve_hand_case_and_identities():
    r = ok("vertical_curve", g1_pct=3, g2_pct=-2, length=200, x=100, y_pvc=100)
    o = r["outputs"]
    assert r["value"] == pytest.approx(101.75)                  # 100 + 3 - 1.25
    assert o["k"] == pytest.approx(40) and o["curve_type"] == "crest"
    assert o["x_turn"] == pytest.approx(120) and o["y_turn"] == pytest.approx(101.8)
    assert o["y_pvt"] == pytest.approx(101.0)                   # 100 + (g1 + g2) / 2 x L
    assert value("vertical_curve", g1_pct=3, g2_pct=-2, length=200, x=200, y_pvc=100) == pytest.approx(o["y_pvt"])
    assert value("vertical_curve", g1_pct=3, g2_pct=-2, length=200, x=0, y_pvc=100) == pytest.approx(100)
    sag = ok("vertical_curve", g1_pct=-2, g2_pct=3, length=200, x=0, y_pvc=100)["outputs"]
    assert sag["curve_type"] == "sag" and sag["x_turn"] == pytest.approx(80)
    err("vertical_curve", g1_pct=3, g2_pct=-2, length=200, x=250, y_pvc=100)


def test_horizontal_curve_elements_and_identities():
    r = ok("horizontal_curve", radius=300, delta_deg=40)
    o = r["outputs"]
    assert r["value"] == pytest.approx(300 * math.radians(40))            # 209.44
    assert o["tangent"] == pytest.approx(300 * math.tan(math.radians(20)))   # 109.19
    assert o["long_chord"] == pytest.approx(205.212, rel=1e-5)
    assert o["external"] == pytest.approx(o["tangent"] * math.tan(math.radians(10)))                 # E = T tan(D/4)
    assert o["middle_ordinate"] == pytest.approx(o["external"] * math.cos(math.radians(20)))        # M = E cos(D/2)
    assert value("min_curve_radius", v=80, e=0.06, f=0.14) == pytest.approx(6400 / (127 * 0.2))     # 251.97 m
    assert value("min_curve_radius", v=50, e=0.06, f=0.14, units="ip") == pytest.approx(2500 / (15 * 0.2))


def test_detention_storage_matches_an_independent_grid_search():
    # independent: fine continuous grid on the same expression, not the harness loop
    c, area, a, b, n, qo = 0.8, 2.0, 1000.0, 10.0, 0.8, 0.05
    best = max(((c * (a / (t / 10 + b) ** n) * area / 360 - qo) * (t / 10) * 60 for t in range(10, 14400)), default=0)
    r = ok("detention_storage_rational", c=c, area=area, a=a, b=b, c_exp=n, q_out=qo)
    assert r["value"] == pytest.approx(best, rel=0.01)
    assert r["value"] > 0 and r["outputs"]["critical_duration_min"] > 1
    assert value("detention_storage_rational", c=c, area=area, a=a, b=b, c_exp=n, q_out=0.0) > r["value"]       # tighter release, more storage
    none = ok("detention_storage_rational", c=c, area=area, a=a, b=b, c_exp=n, q_out=50.0)
    assert none["value"] == 0 and none["warnings"]
    # US units: acres and in/h give cfs directly (no 1/360)
    us = value("detention_storage_rational", c=0.5, area=10, a=60, b=10, c_exp=0.8, q_out=2.0, units="ip")
    assert us > 0


def test_stage_storage_volume():
    pts = [[100, 1000], [101, 1500], [102, 2200]]
    f = (1500 + 1000 + math.sqrt(1000 * 1500)) / 3 + (2200 + 1500 + math.sqrt(1500 * 2200)) / 3        # 1241.58 + 1838.86
    assert value("stage_storage_volume", points=pts, target_elev=102) == pytest.approx(f, rel=1e-9)
    assert value("stage_storage_volume", points=pts, target_elev=102, method="average") == pytest.approx(1250 + 1850)
    part = value("stage_storage_volume", points=pts, target_elev=101.5)
    assert part == pytest.approx(1241.58 + 0.5 * (1500 + 1850 + math.sqrt(1500 * 1850)) / 3, abs=0.05)   # area at 101.5 is 1850
    assert value("stage_storage_volume", points=pts, target_elev=100) == 0
    flat = value("stage_storage_volume", points=[[0, 500], [4, 500]], target_elev=3)                     # a prism
    assert flat == pytest.approx(1500)
    err("stage_storage_volume", points=pts, target_elev=103)
    err("stage_storage_volume", points=[[101, 1], [100, 2]], target_elev=100.5)


def test_channel_shear_stress():
    r = ok("channel_shear_stress", hydraulic_radius=0.5, slope=0.01, depth=0.6)
    assert r["value"] == pytest.approx(49.05) and r["outputs"]["tau_max_bed"] == pytest.approx(58.86)
    assert value("channel_shear_stress", hydraulic_radius=2, slope=0.005, units="ip") == pytest.approx(0.624)


# ------------------------------------------------------------------ structural
def test_snow_drift_hand_case_and_regimes():
    # gamma = 17.9; hd = 0.43 x 4.641589 x 2.514867 - 1.5 = 3.5194; hb = 21/17.9 = 1.1732; hc = 4.8268
    r = ok("snow_drift", pg=30, lu=100, ps=21, h_step=6)
    o = r["outputs"]
    assert o["gamma"] == pytest.approx(17.9) and o["hd"] == pytest.approx(3.5194, rel=1e-4)
    assert o["drift_width"] == pytest.approx(4 * o["hd"]) and r["value"] == pytest.approx(17.9 * 3.5194, rel=1e-4)
    # short step: drift height is capped at hc and the width stretches (but never past 8 hc)
    c = ok("snow_drift", pg=30, lu=100, ps=21, h_step=3)["outputs"]
    assert c["drift_height"] == pytest.approx(c["hc"]) and c["hd"] > c["hc"]
    assert c["drift_width"] == pytest.approx(min(4 * c["hd"] ** 2 / c["hc"], 8 * c["hc"]))
    w = ok("snow_drift", pg=30, lu=100, ps=21, h_step=6, mode="windward")["outputs"]
    assert w["hd"] == pytest.approx(0.75 * o["hd"])
    assert value("snow_drift", pg=30, lu=200, ps=21, h_step=6) > r["value"]                       # longer fetch, bigger drift
    cap = ok("snow_drift", pg=150, lu=100, ps=100, h_step=10)["outputs"]
    assert cap["gamma"] == pytest.approx(30.0)                                                      # density capped at 30 pcf
    assert "no drift can form" in err("snow_drift", pg=30, lu=100, ps=21, h_step=1)


def test_snow_drift_si_and_us_describe_the_same_roof():
    # the same roof in both unit systems must give the same physical answer (this caught a wrong SI constant)
    us = ok("snow_drift", pg=30, lu=100, ps=21, h_step=6)
    si = ok("snow_drift", pg=30 / 20.88543, lu=100 / 3.280839895, ps=21 / 20.88543, h_step=6 / 3.280839895, units="si")
    for key, factor in (("hd", 3.280839895), ("drift_height", 3.280839895), ("drift_width", 3.280839895), ("hb", 3.280839895), ("hc", 3.280839895)):
        assert si["outputs"][key] * factor == pytest.approx(us["outputs"][key], rel=1e-5), key
    assert si["value"] * 20.88543 == pytest.approx(us["value"], rel=1e-5)                         # kPa -> psf
    assert si["outputs"]["gamma"] == pytest.approx(us["outputs"]["gamma"] * 0.157087, rel=1e-5)    # kN/m3 from pcf; also 0.426 pg + 2.2
    assert si["outputs"]["gamma"] == pytest.approx(0.426 * 30 / 20.88543 + 2.2, rel=2e-3)
    # the optional importance multiplier scales the drift height by sqrt(Is)
    imp = ok("snow_drift", pg=30, lu=100, ps=21, h_step=6, is_factor=1.2)["outputs"]
    assert imp["hd"] == pytest.approx(us["outputs"]["hd"] * math.sqrt(1.2))
    # a small fetch gives no drift: reported, not a negative height
    none = ok("snow_drift", pg=10, lu=2, ps=7, h_step=4)           # 0.43 x 2^(1/3) x 20^(1/4) - 1.5 = -0.35 ft
    assert none["value"] == 0 and none["warnings"]


def test_steel_compression_inelastic_and_elastic_branches():
    r = ok("steel_compression_aisc", fy=350, kl=4000, r=50, ag=10000)
    fe = math.pi ** 2 * 200000 / 80 ** 2                                   # 308.43 MPa
    fcr = 0.658 ** (350 / fe) * 350                                          # 217.67 MPa
    assert r["outputs"]["inelastic"] is True and r["outputs"]["fe_mpa"] == pytest.approx(fe)
    assert r["value"] == pytest.approx(0.9 * fcr * 10000 / 1000, rel=1e-9)   # 1959 kN
    e = ok("steel_compression_aisc", fy=350, kl=7500, r=50, ag=10000)       # KL/r = 150 > 112.6
    assert e["outputs"]["inelastic"] is False
    assert e["outputs"]["fcr_mpa"] == pytest.approx(0.877 * math.pi ** 2 * 200000 / 150 ** 2)
    assert e["outputs"]["allowable_kn"] == pytest.approx(e["outputs"]["pn_kn"] / 1.67)
    assert ok("steel_compression_aisc", fy=350, kl=12000, r=50, ag=10000)["warnings"]                # KL/r 240
    # strength never increases with length
    vals = [value("steel_compression_aisc", fy=350, kl=k, r=50, ag=10000) for k in (500, 2000, 4000, 6000, 8000, 10000)]
    assert vals == sorted(vals, reverse=True)
    # continuous across the 4.71 sqrt(E/Fy) switch
    kl_switch = 4.71 * math.sqrt(200000 / 350) * 50
    lo = value("steel_compression_aisc", fy=350, kl=kl_switch * 0.9999, r=50, ag=10000)
    hi = value("steel_compression_aisc", fy=350, kl=kl_switch * 1.0001, r=50, ag=10000)
    assert lo == pytest.approx(hi, rel=2e-3)


def test_rc_column_axial_limit():
    # Po = 0.85 x 30 x 156000 + 420 x 4000 = 5 658 000 N
    assert value("rc_column_axial_max", fc=30, fy=420, ag=160000, ast=4000) == pytest.approx(0.65 * 0.80 * 5658, rel=1e-9)     # 2942.2 kN
    assert value("rc_column_axial_max", fc=30, fy=420, ag=160000, ast=4000, kind="spiral") == pytest.approx(0.75 * 0.85 * 5658, rel=1e-9)
    assert ok("rc_column_axial_max", fc=30, fy=420, ag=160000, ast=800)["warnings"]                     # rho 0.5 %
    err("rc_column_axial_max", fc=30, fy=420, ag=1000, ast=2000)


def test_diaphragm_deflection_hand_case_and_scaling():
    r = ok("diaphragm_deflection", w=0.05, span_l=2400, depth_b=1800, e=29000, a_chord=10, g_prime=10)
    # bending 5 x 0.05 x 2400^4 / (192 x 29000 x 10 x 1800^2) = 0.04598; shear 0.05 x 2400^2 / (8 x 10 x 1800) = 2.0
    assert r["outputs"]["bending"] == pytest.approx(0.045976, rel=1e-4) and r["outputs"]["shear"] == pytest.approx(2.0)
    assert r["value"] == pytest.approx(2.045976, rel=1e-5)
    # the bending term matches the beam formula for an equivalent I = 2 A (b/2)^2
    ei = 29000 * 2 * 10 * 900 ** 2
    assert r["outputs"]["bending"] == pytest.approx(5 * 0.05 * 2400 ** 4 / (384 * ei), rel=1e-9)
    # a stiffer deck (higher G') only reduces the shear term; doubling the load doubles the deflection
    stiff = ok("diaphragm_deflection", w=0.05, span_l=2400, depth_b=1800, e=29000, a_chord=10, g_prime=20)["outputs"]
    assert stiff["shear"] == pytest.approx(1.0) and stiff["bending"] == pytest.approx(r["outputs"]["bending"])
    assert value("diaphragm_deflection", w=0.10, span_l=2400, depth_b=1800, e=29000, a_chord=10, g_prime=10) == pytest.approx(2 * r["value"])
    assert ok("diaphragm_deflection", w=0.05, span_l=9000, depth_b=1800, e=29000, a_chord=10, g_prime=10)["warnings"]     # aspect 5
