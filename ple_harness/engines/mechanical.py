"""Fluid flow, pumps and fans, HVAC and psychrometrics, heat transfer, thermal expansion, fire correlations."""
from __future__ import annotations

import math

from .core import I, R, calc, g6, need, nonneg, positive

D = "mechanical"
G = 9.80665


# ------------------------------------------------------------------------------------- water and air
def _water_density(t: float) -> float:
    """Kell (1975), kg/m3, 0..150 C at 1 atm."""
    num = (999.83952 + 16.945176 * t - 7.9870401e-3 * t ** 2 - 46.170461e-6 * t ** 3
           + 105.56302e-9 * t ** 4 - 280.54253e-12 * t ** 5)
    return num / (1 + 16.879850e-3 * t)


def _water_viscosity(t: float) -> float:
    """Vogel-type fit, Pa s, accurate to a few percent between 0 and 100 C."""
    return 2.414e-5 * 10 ** (247.8 / (t + 273.15 - 140.0))


@calc("water_properties", D, "Water density and viscosity versus temperature",
      "Density, dynamic and kinematic viscosity of liquid water at 1 atm.",
      "rho: Kell (1975) polynomial; mu = 2.414e-5 * 10^(247.8 / (T_K - 140)) Pa s",
      [I("temp_c", "num", "C", "water temperature, 0 to 100")],
      "kg/m3", "Kell 1975 (density); Vogel-type correlation (viscosity)",
      "inputs for Reynolds number and head-loss calculations", "viscosity accurate to about 2.5 percent; glycol mixtures need their own data",
      ("water", "density", "viscosity", "properties", "hydronic"))
def water_properties(temp_c: float) -> dict:
    need(0 <= temp_c <= 100, "temp_c must be 0..100")
    rho, mu = _water_density(temp_c), _water_viscosity(temp_c)
    return R(rho, "kg/m3", [f"rho = {g6(rho)} kg/m3; mu = {g6(mu)} Pa s; nu = {g6(mu / rho)} m2/s"],
             mu_pa_s=mu, nu_m2_s=mu / rho)


@calc("air_density", D, "Air density from temperature and pressure",
      "Density of dry or moist air by the ideal-gas law.",
      "rho = p / (287.042 T) * (1 + W) / (1 + 1.607858 W)",
      [I("temp_c", "num", "C", "dry-bulb temperature"), I("p_kpa", "num", "kPa", "absolute pressure", 101.325),
       I("w", "num", "kg/kg dry air", "humidity ratio (0 for dry air)", 0.0)],
      "kg/m3", "ASHRAE Fundamentals, psychrometrics", "fan and duct calculations, altitude corrections",
      "use the site's actual pressure: standard density 1.2 kg/m3 is wrong at altitude",
      ("air", "density", "altitude", "fan"))
def air_density(temp_c: float, p_kpa: float, w: float) -> dict:
    positive(p_kpa=p_kpa)
    nonneg(w=w)
    T = temp_c + 273.15
    need(T > 0, "temperature below absolute zero")
    rho = p_kpa * 1000.0 / (287.042 * T) * (1 + w) / (1 + 1.607858 * w)
    return R(rho, "kg/m3", [f"rho = {g6(rho)} kg/m3"])


# Hyland-Wexler saturation pressure over water (0..200 C) and ice (-100..0 C), ASHRAE Fundamentals Ch. 1.
def _pws_pa(t_c: float) -> float:
    T = t_c + 273.15
    if t_c >= 0:
        ln = (-5.8002206e3 / T + 1.3914993 - 4.8640239e-2 * T + 4.1764768e-5 * T ** 2
              - 1.4452093e-8 * T ** 3 + 6.5459673 * math.log(T))
    else:
        ln = (-5.6745359e3 / T + 6.3925247 - 9.6778430e-3 * T + 6.2215701e-7 * T ** 2
              + 2.0747825e-9 * T ** 3 - 9.4840240e-13 * T ** 4 + 4.1635019 * math.log(T))
    return math.exp(ln)


def _w_from_pw(pw_kpa: float, p_kpa: float) -> float:
    return 0.621945 * pw_kpa / (p_kpa - pw_kpa)


def _w_from_wetbulb(t: float, twb: float, p_kpa: float) -> float:
    ws = _w_from_pw(_pws_pa(twb) / 1000.0, p_kpa)
    if twb >= 0:
        return ((2501 - 2.326 * twb) * ws - 1.006 * (t - twb)) / (2501 + 1.86 * t - 4.186 * twb)
    return ((2830 - 0.24 * twb) * ws - 1.006 * (t - twb)) / (2830 + 1.86 * t - 2.1 * twb)


@calc("saturation_pressure", D, "Saturation vapour pressure of water",
      "Saturation pressure over liquid water (T >= 0 C) or ice (T < 0 C).",
      "Hyland-Wexler equations (ASHRAE Fundamentals)",
      [I("temp_c", "num", "C", "temperature, -100 to 200")],
      "kPa", "ASHRAE Fundamentals Ch. 1 (Hyland and Wexler 1983)", "psychrometric and vapour-pressure work", "",
      ("saturation", "vapour pressure", "psychrometric"))
def saturation_pressure(temp_c: float) -> dict:
    need(-100 <= temp_c <= 200, "temp_c must be -100..200")
    p = _pws_pa(temp_c) / 1000.0
    return R(p, "kPa", [f"p_ws({g6(temp_c)} C) = {g6(p)} kPa"])


@calc("psychro_state", D, "Moist-air state from dry bulb and one other property",
      "Humidity ratio, relative humidity, dew point, wet bulb, enthalpy, specific volume and density from dry-bulb "
      "temperature, pressure and exactly one of RH, humidity ratio, wet bulb or dew point.",
      "W = 0.621945 p_w / (p - p_w); h = 1.006 t + W (2501 + 1.86 t); v = 0.287042 (t+273.15)(1 + 1.607858 W) / p",
      [I("t_db_c", "num", "C", "dry-bulb temperature"), I("p_kpa", "num", "kPa", "absolute pressure", 101.325),
       I("rh_pct", "num", "percent", "relative humidity (give exactly one of rh_pct, w, t_wb_c, t_dp_c)", -1.0),
       I("w", "num", "kg/kg", "humidity ratio", -1.0), I("t_wb_c", "num", "C", "wet-bulb temperature", -999.0),
       I("t_dp_c", "num", "C", "dew-point temperature", -999.0)],
      "kg/kg", "ASHRAE Fundamentals Ch. 1 psychrometrics", "coil loads, humidification, condensation checks, air-side design",
      "sea-level default pressure: pass the site pressure at altitude", ("psychrometric", "humidity", "dew point", "wet bulb", "enthalpy", "rh", "coil"))
def psychro_state(t_db_c: float, p_kpa: float, rh_pct: float, w: float, t_wb_c: float, t_dp_c: float) -> dict:
    positive(p_kpa=p_kpa)
    given = [rh_pct >= 0, w >= 0, t_wb_c > -900, t_dp_c > -900]
    need(sum(given) == 1, "give exactly one of rh_pct, w, t_wb_c, t_dp_c")
    pws = _pws_pa(t_db_c) / 1000.0
    if rh_pct >= 0:
        need(rh_pct <= 100, "rh_pct must be <= 100")
        pw = rh_pct / 100.0 * pws
    elif w >= 0:
        pw = w * p_kpa / (0.621945 + w)
    elif t_dp_c > -900:
        need(t_dp_c <= t_db_c + 1e-9, "dew point cannot exceed dry bulb")
        pw = _pws_pa(t_dp_c) / 1000.0
    else:
        need(t_wb_c <= t_db_c + 1e-9, "wet bulb cannot exceed dry bulb")
        target = _w_from_wetbulb(t_db_c, t_wb_c, p_kpa)
        pw = target * p_kpa / (0.621945 + target)
    need(pw < p_kpa, "vapour pressure exceeds total pressure")
    W = _w_from_pw(pw, p_kpa)
    rh = pw / pws * 100.0
    h = 1.006 * t_db_c + W * (2501.0 + 1.86 * t_db_c)
    v = 0.287042 * (t_db_c + 273.15) * (1 + 1.607858 * W) / p_kpa
    # dew point: bisection on saturation pressure
    lo, hi = -60.0, t_db_c
    for _ in range(80):
        mid = (lo + hi) / 2
        if _pws_pa(mid) / 1000.0 < pw:
            lo = mid
        else:
            hi = mid
    t_dp = (lo + hi) / 2
    # wet bulb: bisection on the ASHRAE wet-bulb equation
    lo, hi = t_dp, t_db_c
    for _ in range(80):
        mid = (lo + hi) / 2
        if _w_from_wetbulb(t_db_c, mid, p_kpa) < W:
            lo = mid
        else:
            hi = mid
    t_wb = (lo + hi) / 2
    return R(W, "kg/kg", [f"p_w = {g6(pw)} kPa, p_ws = {g6(pws)} kPa", f"W = {g6(W)}; RH = {g6(rh)} percent; h = {g6(h)} kJ/kg"],
             rh_pct=rh, t_dp_c=t_dp, t_wb_c=t_wb, h_kj_kg=h, v_m3_kg=v, rho_kg_m3=(1 + W) / v, pw_kpa=pw)


# ------------------------------------------------------------------------------------- pipe flow
def _friction_factor(re: float, rel: float) -> float:
    if re < 2300:
        return 64.0 / re
    f = 0.25 / math.log10(rel / 3.7 + 5.74 / re ** 0.9) ** 2          # Swamee-Jain start
    for _ in range(60):                                                 # Colebrook fixed point
        new = (-2.0 * math.log10(rel / 3.7 + 2.51 / (re * math.sqrt(f)))) ** -2
        if abs(new - f) < 1e-12:
            return new
        f = new
    return f


@calc("friction_factor", D, "Darcy friction factor",
      "Darcy-Weisbach friction factor: 64/Re for laminar flow, Colebrook-White for turbulent flow.",
      "f = 64/Re (Re < 2300); 1/sqrt(f) = -2 log10(rel/3.7 + 2.51/(Re sqrt(f)))",
      [I("re", "num", "-", "Reynolds number"), I("rel_roughness", "num", "-", "relative roughness epsilon / D")],
      "-", "Colebrook-White (Moody chart)", "pipe and duct pressure drop", "Re between 2300 and 4000 is transitional: result is turbulent branch, treat with care",
      ("friction", "moody", "colebrook", "darcy", "pipe"))
def friction_factor(re: float, rel_roughness: float) -> dict:
    positive(re=re)
    nonneg(rel_roughness=rel_roughness)
    f = _friction_factor(re, rel_roughness)
    warn = ["Reynolds number is in the transitional range (2300-4000)"] if 2300 <= re <= 4000 else []
    return R(f, "-", [f"f = {g6(f)} at Re = {g6(re)}, eps/D = {g6(rel_roughness)}"], warn)


@calc("pipe_pressure_drop", D, "Pipe or duct pressure drop (Darcy-Weisbach)",
      "Velocity, Reynolds number, friction factor and pressure drop for flow in a round pipe or duct, "
      "including minor losses and elevation.",
      "dP = (f L/D + sum K) rho v^2 / 2 + rho g dz;  v = Q / (pi D^2 / 4)",
      [I("flow_m3s", "num", "m3/s", "volumetric flow"), I("d_m", "num", "m", "inside diameter (equivalent diameter for rectangular ducts)"),
       I("length_m", "num", "m", "straight length"), I("roughness_m", "num", "m", "absolute roughness of the wall"),
       I("rho", "num", "kg/m3", "fluid density"), I("mu", "num", "Pa s", "dynamic viscosity"),
       I("k_minor", "num", "-", "sum of minor-loss coefficients (fittings, valves)", 0.0),
       I("dz_m", "num", "m", "elevation gain along the flow (positive uphill)", 0.0)],
      "Pa", "Darcy-Weisbach equation, Colebrook friction factor", "hydronic piping, domestic water, fire water, ducts",
      "round conduits only; use duct_equivalent_diameter for rectangular ducts; pipe roughness and K values come from the task or its references",
      ("pressure drop", "head loss", "pipe", "duct", "hydraulic", "friction loss", "darcy"))
def pipe_pressure_drop(flow_m3s: float, d_m: float, length_m: float, roughness_m: float, rho: float, mu: float,
                       k_minor: float, dz_m: float) -> dict:
    positive(flow_m3s=flow_m3s, d_m=d_m, rho=rho, mu=mu)
    nonneg(length_m=length_m, roughness_m=roughness_m, k_minor=k_minor)
    v = flow_m3s / (math.pi * d_m ** 2 / 4.0)
    re = rho * v * d_m / mu
    f = _friction_factor(re, roughness_m / d_m)
    dyn = rho * v * v / 2.0
    dp_f, dp_m, dp_z = f * length_m / d_m * dyn, k_minor * dyn, rho * G * dz_m
    total = dp_f + dp_m + dp_z
    warn = ["Reynolds number is in the transitional range (2300-4000)"] if 2300 <= re <= 4000 else []
    return R(total, "Pa", [f"v = {g6(v)} m/s; Re = {g6(re)}; f = {g6(f)}",
                           f"friction {g6(dp_f)} Pa + minor {g6(dp_m)} Pa + elevation {g6(dp_z)} Pa = {g6(total)} Pa"], warn,
             velocity_m_s=v, reynolds=re, friction_factor=f, friction_pa=dp_f, minor_pa=dp_m,
             head_loss_m=(dp_f + dp_m) / (rho * G))


@calc("duct_equivalent_diameter", D, "Equivalent round diameter of a rectangular duct",
      "Circular duct with the same friction loss and flow as a rectangular duct a x b.",
      "De = 1.30 (a b)^0.625 / (a + b)^0.25",
      [I("a_m", "num", "m", "duct width"), I("b_m", "num", "m", "duct height")],
      "m", "Huebscher 1948 (ASHRAE Fundamentals duct design)", "converting rectangular ducts for pipe_pressure_drop", "equivalent diameter gives equal friction, not equal area",
      ("duct", "rectangular", "equivalent diameter", "hvac"))
def duct_equivalent_diameter(a_m: float, b_m: float) -> dict:
    positive(a_m=a_m, b_m=b_m)
    de = 1.30 * (a_m * b_m) ** 0.625 / (a_m + b_m) ** 0.25
    return R(de, "m", [f"De = 1.30 * ({g6(a_m)}*{g6(b_m)})^0.625 / ({g6(a_m + b_m)})^0.25 = {g6(de)} m"])


@calc("pump_power", D, "Pump hydraulic and shaft power",
      "Hydraulic power from flow and head, and shaft / motor power from efficiency.",
      "P_hyd = rho g Q H;  P_shaft = P_hyd / efficiency",
      [I("flow_m3s", "num", "m3/s", "flow"), I("head_m", "num", "m", "total dynamic head of the fluid"),
       I("eff", "num", "-", "pump efficiency 0..1", 1.0), I("rho", "num", "kg/m3", "fluid density", 1000.0)],
      "W", "pump fundamentals", "pump and motor sizing", "motor size = shaft power with the service factor from the task", ("pump", "power", "head", "motor", "hydraulic"))
def pump_power(flow_m3s: float, head_m: float, eff: float, rho: float) -> dict:
    positive(flow_m3s=flow_m3s, head_m=head_m, eff=eff, rho=rho)
    need(eff <= 1, "eff must be <= 1")
    ph = rho * G * flow_m3s * head_m
    return R(ph / eff, "W", [f"P_hyd = {g6(ph)} W; P_shaft = {g6(ph / eff)} W"], hydraulic_w=ph)


@calc("npsh_available", D, "Net positive suction head available",
      "NPSHa at the pump suction.",
      "NPSHa = (p_surface - p_vapour) / (rho g) + z_static - h_loss",
      [I("p_surface_pa", "num", "Pa", "absolute pressure on the liquid surface"), I("p_vapour_pa", "num", "Pa", "vapour pressure at the liquid temperature"),
       I("z_static_m", "num", "m", "liquid surface height above the pump centreline (negative for suction lift)"),
       I("h_loss_m", "num", "m", "suction-line head loss"), I("rho", "num", "kg/m3", "fluid density", 1000.0)],
      "m", "pump fundamentals", "cavitation margin checks; compare to NPSH required plus margin from the task", "", ("npsh", "cavitation", "suction", "pump"))
def npsh_available(p_surface_pa: float, p_vapour_pa: float, z_static_m: float, h_loss_m: float, rho: float) -> dict:
    positive(p_surface_pa=p_surface_pa, p_vapour_pa=p_vapour_pa, rho=rho)
    v = (p_surface_pa - p_vapour_pa) / (rho * G) + z_static_m - h_loss_m
    return R(v, "m", [f"NPSHa = {g6(v)} m"])


@calc("affinity_speed", D, "Pump / fan affinity laws, speed change",
      "Flow, head (pressure) and power at a new speed for the same impeller.",
      "Q2 = Q1 (N2/N1); H2 = H1 (N2/N1)^2; P2 = P1 (N2/N1)^3",
      [I("n1", "num", "rpm", "original speed"), I("n2", "num", "rpm", "new speed"), I("q1", "num", "any", "original flow"),
       I("h1", "num", "any", "original head or pressure"), I("p1", "num", "any", "original power")],
      "ratio", "affinity (similarity) laws", "VFD speed changes, fan and pump re-rating",
      "valid near the same efficiency; does not apply against a fixed static head", ("affinity", "fan law", "pump law", "vfd", "speed"))
def affinity_speed(n1: float, n2: float, q1: float, h1: float, p1: float) -> dict:
    positive(n1=n1, n2=n2)
    r = n2 / n1
    return R(r, "ratio", [f"Q2 = {g6(q1 * r)}, H2 = {g6(h1 * r ** 2)}, P2 = {g6(p1 * r ** 3)}"],
             q2=q1 * r, h2=h1 * r ** 2, p2=p1 * r ** 3)


@calc("fan_power", D, "Fan air and shaft power",
      "Air power from flow and total pressure, shaft power from total efficiency.",
      "P_air = Q dP; P_shaft = P_air / efficiency",
      [I("flow_m3s", "num", "m3/s", "air flow"), I("dp_pa", "num", "Pa", "fan total pressure"), I("eff", "num", "-", "total efficiency", 1.0)],
      "W", "fan fundamentals", "fan motor sizing", "", ("fan", "power", "air", "motor"))
def fan_power(flow_m3s: float, dp_pa: float, eff: float) -> dict:
    positive(flow_m3s=flow_m3s, dp_pa=dp_pa, eff=eff)
    need(eff <= 1, "eff must be <= 1")
    return R(flow_m3s * dp_pa / eff, "W", [f"P_air = {g6(flow_m3s * dp_pa)} W; P_shaft = {g6(flow_m3s * dp_pa / eff)} W"])


# ------------------------------------------------------------------------------------- heat
@calc("sensible_heat_flow", D, "Heat carried by a flowing fluid",
      "Heat rate from volumetric flow and temperature change.",
      "Q = rho V_dot cp dT",
      [I("flow_m3s", "num", "m3/s", "volumetric flow"), I("dt_k", "num", "K", "temperature change"),
       I("rho", "num", "kg/m3", "density", 1000.0), I("cp_j_kgk", "num", "J/(kg K)", "specific heat", 4186.0)],
      "W", "energy balance", "coil, boiler, chiller and heat exchanger loads", "defaults are for water near 15-20 C", ("heat", "load", "coil", "water", "energy balance", "chiller"))
def sensible_heat_flow(flow_m3s: float, dt_k: float, rho: float, cp_j_kgk: float) -> dict:
    positive(flow_m3s=flow_m3s, rho=rho, cp_j_kgk=cp_j_kgk)
    q = rho * flow_m3s * cp_j_kgk * dt_k
    return R(q, "W", [f"Q = {g6(rho)} * {g6(flow_m3s)} * {g6(cp_j_kgk)} * {g6(dt_k)} = {g6(q)} W"])


@calc("flow_for_heat", D, "Flow required to carry a heat load",
      "Volumetric flow needed for a given heat rate and temperature change.",
      "V_dot = Q / (rho cp dT)",
      [I("q_w", "num", "W", "heat rate"), I("dt_k", "num", "K", "temperature change"),
       I("rho", "num", "kg/m3", "density", 1000.0), I("cp_j_kgk", "num", "J/(kg K)", "specific heat", 4186.0)],
      "m3/s", "energy balance", "sizing hydronic and air flows from loads", "for air use rho about 1.2 and cp about 1006", ("flow", "gpm", "cfm", "heat", "load", "sizing"))
def flow_for_heat(q_w: float, dt_k: float, rho: float, cp_j_kgk: float) -> dict:
    positive(q_w=q_w, dt_k=dt_k, rho=rho, cp_j_kgk=cp_j_kgk)
    v = q_w / (rho * cp_j_kgk * dt_k)
    return R(v, "m3/s", [f"V = {g6(q_w)} / ({g6(rho)} * {g6(cp_j_kgk)} * {g6(dt_k)}) = {g6(v)} m3/s"])


@calc("hvac_rules_ip", D, "HVAC rules of thumb in US units",
      "Sensible and total air heat, and hydronic heat, in Btu/h from cfm, gpm and temperature or enthalpy change.",
      "sensible = 1.08 cfm dT(F); total = 4.5 cfm dh(Btu/lb); hydronic = 500 gpm dT(F)",
      [I("kind", "str", "sensible|total|hydronic", "which rule"), I("flow", "num", "cfm or gpm", "air flow (cfm) or water flow (gpm)"),
       I("delta", "num", "F or Btu/lb", "temperature change in F (sensible, hydronic) or enthalpy change in Btu/lb (total)")],
      "Btu/h", "standard-air and water constants (1.08 = 60 x 0.075 x 0.24; 4.5 = 60 x 0.075; 500 = 60 x 8.33)",
      "quick US-unit checks of loads and flows", "constants assume standard air (0.075 lb/ft3) and water near 60 F; correct for altitude or glycol",
      ("hvac", "cfm", "gpm", "btu", "sensible", "tons", "us units"))
def hvac_rules_ip(kind: str, flow: float, delta: float) -> dict:
    positive(flow=flow)
    k = {"sensible": 1.08, "total": 4.5, "hydronic": 500.0}.get(kind.strip().lower())
    need(k is not None, "kind must be sensible, total or hydronic")
    q = k * flow * delta
    return R(q, "Btu/h", [f"Q = {k} * {g6(flow)} * {g6(delta)} = {g6(q)} Btu/h = {g6(q / 12000)} tons = {g6(q * 0.29307107)} W"],
             tons=q / 12000.0, watts=q * 0.29307107)


@calc("conduction_wall", D, "Heat loss through a layered wall",
      "Overall resistance, U-value and heat flow through series layers plus optional surface films.",
      "R_total = sum(t_i / k_i) + R_film_in + R_film_out; U = 1/R_total; Q = U A dT",
      [I("layers", "list", "[[thickness_m, k_w_mk], ...]", "layers in series"),
       I("area_m2", "num", "m2", "area"), I("dt_k", "num", "K", "temperature difference across the assembly"),
       I("r_film_in", "num", "m2 K/W", "inside surface film resistance", 0.0), I("r_film_out", "num", "m2 K/W", "outside film resistance", 0.0)],
      "W", "steady-state conduction", "envelope loads and insulation checks", "series layers only: parallel paths (framing) need an area-weighted method",
      ("conduction", "wall", "u value", "r value", "insulation", "envelope", "heat loss"))
def conduction_wall(layers: list, area_m2: float, dt_k: float, r_film_in: float, r_film_out: float) -> dict:
    need(layers, "layers is empty")
    positive(area_m2=area_m2)
    rt = r_film_in + r_film_out
    for lay in layers:
        need(len(lay) == 2 and float(lay[0]) > 0 and float(lay[1]) > 0, "each layer is [thickness_m > 0, k > 0]")
        rt += float(lay[0]) / float(lay[1])
    u = 1.0 / rt
    return R(u * area_m2 * dt_k, "W", [f"R_total = {g6(rt)} m2K/W; U = {g6(u)} W/m2K", f"Q = {g6(u)} * {g6(area_m2)} * {g6(dt_k)} = {g6(u * area_m2 * dt_k)} W"],
             u_w_m2k=u, r_total=rt)


@calc("conduction_cylinder", D, "Heat loss through pipe insulation",
      "Radial conduction through a cylindrical shell (insulated pipe).",
      "Q = 2 pi k L dT / ln(r_outer / r_inner)",
      [I("r_inner_m", "num", "m", "inner radius (pipe outside radius)"), I("r_outer_m", "num", "m", "outer radius of the insulation"),
       I("k_w_mk", "num", "W/(m K)", "insulation conductivity"), I("length_m", "num", "m", "pipe length"),
       I("dt_k", "num", "K", "temperature difference across the insulation")],
      "W", "steady-state radial conduction", "pipe insulation thickness and loss checks", "excludes surface film resistance; add it for surface temperature work", ("insulation", "pipe", "cylinder", "heat loss", "conduction"))
def conduction_cylinder(r_inner_m: float, r_outer_m: float, k_w_mk: float, length_m: float, dt_k: float) -> dict:
    positive(r_inner_m=r_inner_m, k_w_mk=k_w_mk, length_m=length_m)
    need(r_outer_m > r_inner_m, "r_outer_m must exceed r_inner_m")
    q = 2 * math.pi * k_w_mk * length_m * dt_k / math.log(r_outer_m / r_inner_m)
    return R(q, "W", [f"Q = 2 pi {g6(k_w_mk)} {g6(length_m)} {g6(dt_k)} / ln({g6(r_outer_m / r_inner_m)}) = {g6(q)} W"])


@calc("lmtd", D, "Log-mean temperature difference",
      "LMTD for counterflow or parallel-flow heat exchangers, with optional duty from U and A.",
      "LMTD = (dT1 - dT2) / ln(dT1 / dT2); counter: dT1 = Th_in - Tc_out, dT2 = Th_out - Tc_in",
      [I("th_in", "num", "C", "hot inlet"), I("th_out", "num", "C", "hot outlet"), I("tc_in", "num", "C", "cold inlet"),
       I("tc_out", "num", "C", "cold outlet"), I("flow", "str", "counter|parallel", "arrangement", "counter"),
       I("u_w_m2k", "num", "W/(m2 K)", "overall U (0 to skip duty)", 0.0), I("area_m2", "num", "m2", "heat transfer area", 0.0)],
      "K", "heat exchanger theory", "coil, exchanger and chiller sizing checks", "single-pass only; multipass shell-and-tube needs an F correction factor", ("lmtd", "heat exchanger", "ua", "duty"))
def lmtd(th_in: float, th_out: float, tc_in: float, tc_out: float, flow: str, u_w_m2k: float, area_m2: float) -> dict:
    if flow == "counter":
        d1, d2 = th_in - tc_out, th_out - tc_in
    elif flow == "parallel":
        d1, d2 = th_in - tc_in, th_out - tc_out
    else:
        raise ValueError("flow must be counter or parallel")
    need(d1 > 0 and d2 > 0, f"temperature cross: end differences are {g6(d1)} and {g6(d2)} K")
    L = d1 if abs(d1 - d2) < 1e-9 else (d1 - d2) / math.log(d1 / d2)
    out = {"duty_w": u_w_m2k * area_m2 * L} if u_w_m2k > 0 and area_m2 > 0 else {}
    return R(L, "K", [f"dT1 = {g6(d1)}, dT2 = {g6(d2)}, LMTD = {g6(L)} K"], **out)


@calc("hx_effectiveness_ntu", D, "Heat exchanger effectiveness from NTU",
      "Effectiveness of a counterflow or parallel-flow exchanger.",
      "counter: (1 - exp(-NTU (1 - Cr))) / (1 - Cr exp(-NTU (1 - Cr))); parallel: (1 - exp(-NTU (1 + Cr))) / (1 + Cr)",
      [I("ntu", "num", "-", "number of transfer units UA / Cmin"), I("cr", "num", "-", "capacity ratio Cmin / Cmax, 0..1"),
       I("flow", "str", "counter|parallel", "arrangement", "counter")],
      "-", "effectiveness-NTU method (Kays and London)", "rating an exchanger when outlet temperatures are unknown", "", ("ntu", "effectiveness", "heat exchanger"))
def hx_effectiveness_ntu(ntu: float, cr: float, flow: str) -> dict:
    positive(ntu=ntu)
    need(0 <= cr <= 1, "cr must be 0..1")
    if flow == "counter":
        e = ntu / (1 + ntu) if abs(cr - 1) < 1e-9 else (1 - math.exp(-ntu * (1 - cr))) / (1 - cr * math.exp(-ntu * (1 - cr)))
    elif flow == "parallel":
        e = (1 - math.exp(-ntu * (1 + cr))) / (1 + cr)
    else:
        raise ValueError("flow must be counter or parallel")
    return R(e, "-", [f"effectiveness = {g6(e)}"])


@calc("dittus_boelter", D, "Forced-convection Nusselt number in a pipe",
      "Nusselt number for turbulent flow in a smooth tube, and film coefficient if k and D are given.",
      "Nu = 0.023 Re^0.8 Pr^n; n = 0.4 heating the fluid, 0.3 cooling it; h = Nu k / D",
      [I("re", "num", "-", "Reynolds number (above 10000)"), I("pr", "num", "-", "Prandtl number (0.6 to 160)"),
       I("heating", "bool", "-", "true if the fluid is being heated", True),
       I("k_w_mk", "num", "W/(m K)", "fluid conductivity (0 to skip h)", 0.0), I("d_m", "num", "m", "inside diameter", 0.0)],
      "-", "Dittus and Boelter correlation", "film coefficient for coils and exchangers", "turbulent, fully developed flow; modest property variation", ("convection", "nusselt", "film coefficient", "heat transfer"))
def dittus_boelter(re: float, pr: float, heating: bool, k_w_mk: float, d_m: float) -> dict:
    positive(re=re, pr=pr)
    nu = 0.023 * re ** 0.8 * pr ** (0.4 if heating else 0.3)
    warn = ["Re below 10000: correlation is outside its range"] if re < 1e4 else []
    out = {"h_w_m2k": nu * k_w_mk / d_m} if k_w_mk > 0 and d_m > 0 else {}
    return R(nu, "-", [f"Nu = {g6(nu)}"], warn, **out)


@calc("thermal_expansion", D, "Linear thermal expansion",
      "Length change of a pipe, duct or member with temperature.",
      "dL = alpha L dT",
      [I("alpha_per_k", "num", "1/K", "coefficient of thermal expansion"), I("length_m", "num", "m", "length"), I("dt_k", "num", "K", "temperature change")],
      "m", "linear expansion", "expansion loops, anchors, joint gaps", "", ("expansion", "thermal", "pipe", "loop", "anchor"))
def thermal_expansion(alpha_per_k: float, length_m: float, dt_k: float) -> dict:
    positive(alpha_per_k=alpha_per_k, length_m=length_m)
    return R(alpha_per_k * length_m * dt_k, "m", [f"dL = {g6(alpha_per_k)} * {g6(length_m)} * {g6(dt_k)} = {g6(alpha_per_k * length_m * dt_k)} m"])


# ------------------------------------------------------------------------------------- fire
_ALPHA = {"slow": 0.00293, "medium": 0.01172, "fast": 0.0469, "ultrafast": 0.1876}


@calc("fire_tsquared_hrr", D, "t-squared fire heat release rate",
      "Heat release rate of a growing fire.",
      "Q = alpha t^2; alpha (kW/s2): slow 0.00293, medium 0.01172, fast 0.0469, ultrafast 0.1876",
      [I("t_s", "num", "s", "time since effective ignition"), I("growth", "str", "slow|medium|fast|ultrafast", "growth class ('' to use alpha)", ""),
       I("alpha_kw_s2", "num", "kW/s2", "growth coefficient if growth is blank", 0.0)],
      "kW", "NFPA 72 Annex B / NFPA 92 design fire", "design fires for smoke control and for checking fire-simulation inputs", "", ("fire", "heat release", "t squared", "hrr", "design fire"))
def fire_tsquared_hrr(t_s: float, growth: str, alpha_kw_s2: float) -> dict:
    nonneg(t_s=t_s)
    a = _ALPHA[growth.strip().lower()] if growth.strip() else alpha_kw_s2
    need(a > 0, "give a growth class or a positive alpha")
    q = a * t_s ** 2
    return R(q, "kW", [f"Q = {g6(a)} * {g6(t_s)}^2 = {g6(q)} kW"], alpha_kw_s2=a)


@calc("heskestad_flame_height", D, "Mean flame height of a pool or compartment fire",
      "Flame height from heat release rate and fire diameter.",
      "Lf = 0.235 Q^(2/5) - 1.02 D  (Q in kW, D in m)",
      [I("q_kw", "num", "kW", "total heat release rate"), I("d_m", "num", "m", "equivalent fire diameter")],
      "m", "Heskestad (SFPE Handbook)", "plume and smoke layer checks", "axisymmetric fire in open air", ("flame height", "heskestad", "fire", "plume"))
def heskestad_flame_height(q_kw: float, d_m: float) -> dict:
    positive(q_kw=q_kw, d_m=d_m)
    lf = 0.235 * q_kw ** 0.4 - 1.02 * d_m
    return R(max(lf, 0.0), "m", [f"Lf = 0.235 * {g6(q_kw)}^0.4 - 1.02 * {g6(d_m)} = {g6(lf)} m"])


@calc("plume_centerline_temp", D, "Axisymmetric plume centreline temperature rise",
      "Temperature rise on the plume axis above the flame.",
      "dT0 = 25 Qc^(2/3) (z - z0)^(-5/3); z0 = 0.083 Q^(2/5) - 1.02 D",
      [I("q_kw", "num", "kW", "total heat release rate"), I("d_m", "num", "m", "equivalent fire diameter"),
       I("z_m", "num", "m", "height above the fire source"), I("conv_fraction", "num", "-", "convective fraction Qc/Q", 0.7)],
      "K", "Heskestad plume correlation (SFPE Handbook)", "ceiling temperature, detector response, validating simulation output",
      "valid only above the mean flame height; warns otherwise", ("plume", "ceiling jet", "temperature rise", "fire", "heskestad"))
def plume_centerline_temp(q_kw: float, d_m: float, z_m: float, conv_fraction: float) -> dict:
    positive(q_kw=q_kw, d_m=d_m, z_m=z_m, conv_fraction=conv_fraction)
    qc = q_kw * conv_fraction
    z0 = 0.083 * q_kw ** 0.4 - 1.02 * d_m
    lf = 0.235 * q_kw ** 0.4 - 1.02 * d_m
    need(z_m > z0, "z is below the virtual origin")
    dt = 25.0 * qc ** (2.0 / 3.0) * (z_m - z0) ** (-5.0 / 3.0)
    warn = [f"z = {g6(z_m)} m is within the flame ({g6(lf)} m): correlation not valid there"] if z_m < lf else []
    return R(dt, "K", [f"Qc = {g6(qc)} kW; z0 = {g6(z0)} m; dT0 = {g6(dt)} K"], warn, virtual_origin_m=z0)


@calc("plume_mass_flow", D, "Axisymmetric plume mass flow (smoke production)",
      "Mass flow entrained in the plume at a given height, for smoke control sizing.",
      "z > zl: m = 0.071 Qc^(1/3) z^(5/3) + 0.0018 Qc; z <= zl: m = 0.032 Qc^(3/5) z; zl = 0.166 Qc^(2/5)",
      [I("qc_kw", "num", "kW", "convective heat release rate"), I("z_m", "num", "m", "height above the fuel surface to the smoke layer interface")],
      "kg/s", "NFPA 92 axisymmetric plume equations", "smoke exhaust rate for atria and large spaces", "check the code edition's equations and unit system", ("plume", "smoke", "exhaust", "nfpa 92", "mass flow"))
def plume_mass_flow(qc_kw: float, z_m: float) -> dict:
    positive(qc_kw=qc_kw, z_m=z_m)
    zl = 0.166 * qc_kw ** 0.4
    m = 0.032 * qc_kw ** 0.6 * z_m if z_m <= zl else 0.071 * qc_kw ** (1 / 3) * z_m ** (5 / 3) + 0.0018 * qc_kw
    return R(m, "kg/s", [f"zl = {g6(zl)} m; m = {g6(m)} kg/s"], limiting_height_m=zl)
