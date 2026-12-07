"""Structural loads (ASCE 7 style), beams and sections, steel and concrete strength formulas, footings, diaphragms.

Load and resistance factors that depend on the edition of a standard are inputs, not stored tables.
"""
from __future__ import annotations

import math

from .core import I, R, calc, g6, need, nonneg, positive

D = "structural"

# Exposure constants (alpha, zg in ft) from the ASCE 7-10 / 7-16 / 7-22 velocity pressure exposure tables.
_EXPOSURE = {"B": (7.0, 1200.0), "C": (9.5, 900.0), "D": (11.5, 700.0)}


# ------------------------------------------------------------------------------------- wind
@calc("wind_kz", D, "Velocity pressure exposure coefficient Kz",
      "Kz at height z from the exposure category, by the power-law equation.",
      "Kz = 2.01 (max(z, 15 ft) / zg)^(2/alpha) for z <= zg; B: alpha 7.0, zg 1200 ft; C: 9.5, 900 ft; D: 11.5, 700 ft",
      [I("z", "num", "ft or m", "height above ground"), I("exposure", "str", "B|C|D", "exposure category"),
       I("units", "str", "ft|m", "unit of z", "ft")],
      "-", "ASCE 7-10, 7-16, 7-22 Chapter 26 (Table 26.10-1 / 26.11-1 and notes)", "wind pressure at a height",
      "z below 15 ft uses the 15 ft value (Kz is constant below 15 ft except in exposure B for C&C per the code's note); "
      "the task's table value governs if it differs", ("wind", "kz", "exposure", "asce 7", "velocity pressure"))
def wind_kz(z: float, exposure: str, units: str) -> dict:
    positive(z=z)
    ex = exposure.strip().upper()
    need(ex in _EXPOSURE, "exposure must be B, C or D")
    need(units in ("ft", "m"), "units must be ft or m")
    z_ft = z / 0.3048 if units == "m" else z
    a, zg = _EXPOSURE[ex]
    need(z_ft <= zg, f"z exceeds the gradient height {zg} ft")
    kz = 2.01 * (max(z_ft, 15.0) / zg) ** (2.0 / a)
    return R(kz, "-", [f"Kz = 2.01 * ({g6(max(z_ft, 15.0))}/{g6(zg)})^(2/{a}) = {g6(kz)}"])


@calc("wind_velocity_pressure", D, "Wind velocity pressure qz",
      "Velocity pressure at height z.",
      "IP: qz = 0.00256 Kz Kzt Kd Ke V^2 (psf, V in mph); SI: qz = 0.613 Kz Kzt Kd Ke V^2 (N/m2, V in m/s)",
      [I("v", "num", "mph or m/s", "basic wind speed"), I("kz", "num", "-", "exposure coefficient (wind_kz or the task's table)"),
       I("kzt", "num", "-", "topographic factor", 1.0), I("kd", "num", "-", "directionality factor from the task", 0.85),
       I("ke", "num", "-", "ground elevation factor (1.0 in ASCE 7-10)", 1.0), I("units", "str", "ip|si", "unit system", "ip")],
      "psf or N/m2", "ASCE 7-16 Eq. 26.10-1 (7-10 omits Ke)", "base for every wind pressure calculation",
      "check which edition and which Kd the task uses; the wind speed is the ultimate (7-16) or nominal (7-10) value as the task states",
      ("wind", "velocity pressure", "qz", "asce 7"))
def wind_velocity_pressure(v: float, kz: float, kzt: float, kd: float, ke: float, units: str) -> dict:
    positive(v=v, kz=kz, kzt=kzt, kd=kd, ke=ke)
    need(units in ("ip", "si"), "units must be ip or si")
    c = 0.00256 if units == "ip" else 0.613
    q = c * kz * kzt * kd * ke * v * v
    return R(q, "psf" if units == "ip" else "N/m2", [f"q = {c} * {g6(kz)} * {g6(kzt)} * {g6(kd)} * {g6(ke)} * {g6(v)}^2 = {g6(q)}"])


@calc("wind_surface_pressure", D, "Design wind pressure on a surface",
      "Net design pressure with internal pressure acting both ways; returns the governing value.",
      "p = q (G Cp) - qi (GCpi) and p = q (G Cp) + qi (GCpi)",
      [I("q", "num", "psf or Pa", "velocity pressure at the reference height"), I("gcp", "num", "-", "G*Cp (rigid MWFRS) or GCp (components and cladding), signed"),
       I("qi", "num", "same as q", "velocity pressure for internal pressure (usually q at mean roof height)"),
       I("gcpi", "num", "-", "internal pressure coefficient magnitude (e.g. 0.18 enclosed)")],
      "same as q", "ASCE 7-16 Eq. 27.3-1 and 30.3-1", "wall, roof and component pressures",
      "positive = toward the surface; apply the minimum design pressure from the code separately (16 psf walls, 8 psf roofs for MWFRS)",
      ("wind", "pressure", "cladding", "mwfrs", "components", "uplift", "suction"))
def wind_surface_pressure(q: float, gcp: float, qi: float, gcpi: float) -> dict:
    positive(q=q, qi=qi)
    nonneg(gcpi=gcpi)
    p1, p2 = q * gcp - qi * gcpi, q * gcp + qi * gcpi
    gov = p1 if abs(p1) >= abs(p2) else p2
    return R(gov, "same as q", [f"internal suction case {g6(p2)}; internal pressure case {g6(p1)}; governing {g6(gov)}"],
             p_internal_positive=p1, p_internal_negative=p2)


@calc("snow_flat_roof", D, "Flat roof snow load",
      "Flat roof snow load from ground snow load with the minimum-value rule.",
      "pf = 0.7 Ce Ct Is pg; minimum: Is pg if pg <= 20 psf, else 20 Is",
      [I("pg", "num", "psf or kPa", "ground snow load"), I("ce", "num", "-", "exposure factor from the task"), I("ct", "num", "-", "thermal factor from the task"),
       I("is_factor", "num", "-", "snow importance factor", 1.0), I("units", "str", "psf|kpa", "unit of pg (minimum rule uses 20 psf = 0.958 kPa)", "psf")],
      "same as pg", "ASCE 7-16 Section 7.3 and 7.3.4", "roof gravity loads", "unbalanced, drift and sliding snow, rain-on-snow surcharge are separate checks", ("snow", "roof", "gravity", "asce 7"))
def snow_flat_roof(pg: float, ce: float, ct: float, is_factor: float, units: str) -> dict:
    positive(pg=pg, ce=ce, ct=ct, is_factor=is_factor)
    lim = 20.0 if units == "psf" else 0.958
    pf = 0.7 * ce * ct * is_factor * pg
    pmin = is_factor * pg if pg <= lim else lim * is_factor
    return R(max(pf, pmin), units, [f"pf = {g6(pf)}, minimum {g6(pmin)} -> {g6(max(pf, pmin))}"], pf_unminimised=pf, minimum=pmin)


# ------------------------------------------------------------------------------------- seismic
@calc("seismic_period_approx", D, "Approximate fundamental period",
      "Approximate building period from height.",
      "Ta = Ct hn^x",
      [I("hn", "num", "ft or m", "structural height above base, in the unit that matches Ct"), I("ct", "num", "-", "Ct from the task's table (e.g. 0.028 for steel MRF in ft)"),
       I("x", "num", "-", "exponent from the task's table (e.g. 0.8)")],
      "s", "ASCE 7-16 Eq. 12.8-7 and Table 12.8-2", "seismic base shear", "Ct is unit dependent: use the table column for ft or m", ("seismic", "period", "ta", "asce 7"))
def seismic_period_approx(hn: float, ct: float, x: float) -> dict:
    positive(hn=hn, ct=ct, x=x)
    t = ct * hn ** x
    return R(t, "s", [f"Ta = {g6(ct)} * {g6(hn)}^{g6(x)} = {g6(t)} s"])


@calc("seismic_cs", D, "Seismic response coefficient Cs",
      "ELF seismic response coefficient with its upper and lower limits.",
      "Cs = SDS/(R/Ie); upper SD1/(T R/Ie) (T <= TL) or SD1 TL/(T^2 R/Ie); lower max(0.044 SDS Ie, 0.01) and 0.5 S1/(R/Ie) if S1 >= 0.6",
      [I("sds", "num", "g", "design short-period spectral acceleration"), I("sd1", "num", "g", "design 1-s spectral acceleration"),
       I("r", "num", "-", "response modification coefficient from the task"), I("ie", "num", "-", "seismic importance factor"),
       I("t", "num", "s", "period used (Ta or the computed period within limits)"), I("tl", "num", "s", "long-period transition"),
       I("s1", "num", "g", "mapped 1-s acceleration", 0.0)],
      "-", "ASCE 7-10 / 7-16 Eq. 12.8-2 to 12.8-6", "equivalent lateral force base shear",
      "ASCE 7-22 changed the minimum Cs and some period rules: use the equations of the edition in the task", ("seismic", "cs", "base shear", "elf", "asce 7"))
def seismic_cs(sds: float, sd1: float, r: float, ie: float, t: float, tl: float, s1: float) -> dict:
    positive(sds=sds, sd1=sd1, r=r, ie=ie, t=t, tl=tl)
    ri = r / ie
    cs = sds / ri
    upper = sd1 / (t * ri) if t <= tl else sd1 * tl / (t * t * ri)
    lower = max(0.044 * sds * ie, 0.01)
    if s1 >= 0.6:
        lower = max(lower, 0.5 * s1 / ri)
    gov = min(cs, upper)
    gov = max(gov, lower)
    return R(gov, "-", [f"Cs = {g6(cs)}; upper limit {g6(upper)}; lower limit {g6(lower)} -> {g6(gov)}"], cs_basic=cs, upper=upper, lower=lower)


@calc("seismic_vertical_distribution", D, "Vertical distribution of seismic force",
      "Story forces and shears from base shear and story weights and heights.",
      "Fx = Cvx V; Cvx = wx hx^k / sum(wi hi^k); k = 1 (T <= 0.5 s), 2 (T >= 2.5 s), linear between",
      [I("levels", "list", "[[w_i, h_i], ...]", "story weight and height above base, bottom to top"), I("v", "num", "same as w", "base shear"),
       I("t", "num", "s", "period")],
      "same as V", "ASCE 7-16 Section 12.8.3", "story forces for lateral design", "", ("seismic", "story force", "distribution", "cvx", "elf"))
def seismic_vertical_distribution(levels: list, v: float, t: float) -> dict:
    need(levels, "levels is empty")
    positive(v=v, t=t)
    k = 1.0 if t <= 0.5 else 2.0 if t >= 2.5 else 1.0 + (t - 0.5) / 2.0
    wh = [float(w) * float(h) ** k for w, h in levels]
    tot = sum(wh)
    need(tot > 0, "weights and heights must be positive")
    f = [v * x / tot for x in wh]
    shears, acc = [], 0.0
    for x in reversed(f):
        acc += x
        shears.append(acc)
    shears.reverse()
    return R(max(f), "same as V", [f"k = {g6(k)}; F = {[round(x, 4) for x in f]}"], k=k, forces=f, story_shears=shears)


@calc("seismic_component_force", D, "Seismic force on a nonstructural component or equipment support",
      "Horizontal design force on equipment, ducts, piping and their supports, with upper and lower bounds.",
      "Fp = 0.4 ap SDS Wp / (Rp/Ip) (1 + 2 z/h); 0.3 SDS Ip Wp <= Fp <= 1.6 SDS Ip Wp; vertical +/- 0.2 SDS Wp",
      [I("ap", "num", "-", "component amplification factor from the task's table"), I("sds", "num", "g", "design short-period acceleration"),
       I("wp", "num", "force", "component operating weight"), I("rp", "num", "-", "component response modification factor from the task's table"),
       I("ip", "num", "-", "component importance factor (1.0 or 1.5)"), I("z_over_h", "num", "-", "attachment height / roof height, 0..1")],
      "same as Wp", "ASCE 7-16 Eq. 13.3-1 to 13.3-3 and 13.3.1", "rooftop equipment, anchorage, seismic bracing",
      "ap, Rp from the task's table (Tables 13.5-1 and 13.6-1); z/h = 1 at or above the roof; edition differences exist (7-22 revises several factors)",
      ("seismic", "equipment", "anchorage", "nonstructural", "component", "fp", "rooftop", "support"))
def seismic_component_force(ap: float, sds: float, wp: float, rp: float, ip: float, z_over_h: float) -> dict:
    positive(ap=ap, sds=sds, wp=wp, rp=rp, ip=ip)
    need(0 <= z_over_h <= 1, "z_over_h must be 0..1")
    fp = 0.4 * ap * sds * wp / (rp / ip) * (1 + 2 * z_over_h)
    lo, hi = 0.3 * sds * ip * wp, 1.6 * sds * ip * wp
    gov = min(max(fp, lo), hi)
    return R(gov, "same as Wp", [f"Fp = {g6(fp)}; bounds [{g6(lo)}, {g6(hi)}] -> {g6(gov)}", f"vertical +/- {g6(0.2 * sds * wp)}"],
             fp_unbounded=fp, min_fp=lo, max_fp=hi, vertical=0.2 * sds * wp)


# ------------------------------------------------------------------------------------- load combinations
@calc("asce7_load_combinations", D, "ASCE 7 basic load combinations",
      "Every LRFD or ASD basic combination, with the governing maximum and minimum.",
      "LRFD: 1.4D; 1.2D+1.6L+0.5(Lr|S|R); 1.2D+1.6(Lr|S|R)+(L|0.5W); 1.2D+1W+L+0.5(Lr|S|R); 1.2D+1E+L+0.2S; 0.9D+1W; 0.9D+1E. "
      "ASD: D; D+L; D+(Lr|S|R); D+0.75L+0.75(Lr|S|R); D+(0.6W|0.7E); ...; 0.6D+0.6W; 0.6D+0.7E",
      [I("method", "str", "lrfd|asd", "design method"), I("d", "num", "any", "dead load effect"), I("l", "num", "same", "live load effect", 0.0),
       I("lr", "num", "same", "roof live", 0.0), I("s", "num", "same", "snow", 0.0), I("r", "num", "same", "rain", 0.0),
       I("w", "num", "same", "wind (signed: negative for uplift)", 0.0), I("e", "num", "same", "seismic (signed; strength level for LRFD)", 0.0)],
      "same as loads", "ASCE 7-16 Sections 2.3.1 and 2.4.1", "combining gravity, wind and seismic effects for member checks",
      "pass load EFFECTS (moment, axial, shear) of one kind at a time, with signs; ASCE 7-22 and local codes add or change combinations; "
      "e carries the strength-level seismic effect and the user adds redundancy and overstrength factors first",
      ("load combination", "lrfd", "asd", "factored", "governing", "asce 7", "gravity", "wind", "seismic"))
def asce7_load_combinations(method: str, d: float, l: float, lr: float, s: float, r: float, w: float, e: float) -> dict:
    alts = [("Lr", lr), ("S", s), ("R", r)]
    combos: list[tuple[str, float]] = []
    m = method.strip().lower()
    if m == "lrfd":
        combos.append(("1.4D", 1.4 * d))
        for n, x in alts:
            combos.append((f"1.2D+1.6L+0.5{n}", 1.2 * d + 1.6 * l + 0.5 * x))
            combos.append((f"1.2D+1.6{n}+L", 1.2 * d + 1.6 * x + l))
            combos.append((f"1.2D+1.6{n}+0.5W", 1.2 * d + 1.6 * x + 0.5 * w))
            combos.append((f"1.2D+1.0W+L+0.5{n}", 1.2 * d + w + l + 0.5 * x))
        combos.append(("1.2D+1.0E+L+0.2S", 1.2 * d + e + l + 0.2 * s))
        combos.append(("0.9D+1.0W", 0.9 * d + w))
        combos.append(("0.9D+1.0E", 0.9 * d + e))
    elif m == "asd":
        combos += [("D", d), ("D+L", d + l)]
        for n, x in alts:
            combos.append((f"D+{n}", d + x))
            combos.append((f"D+0.75L+0.75{n}", d + 0.75 * l + 0.75 * x))
            combos.append((f"D+0.75L+0.75(0.6W)+0.75{n}", d + 0.75 * l + 0.75 * 0.6 * w + 0.75 * x))
        combos += [("D+0.6W", d + 0.6 * w), ("D+0.7E", d + 0.7 * e), ("D+0.75L+0.75(0.7E)+0.75S", d + 0.75 * l + 0.75 * 0.7 * e + 0.75 * s),
                   ("0.6D+0.6W", 0.6 * d + 0.6 * w), ("0.6D+0.7E", 0.6 * d + 0.7 * e)]
    else:
        raise ValueError("method must be lrfd or asd")
    hi = max(combos, key=lambda c: c[1])
    lo = min(combos, key=lambda c: c[1])
    return R(hi[1], "same as loads", [f"{n}: {g6(v)}" for n, v in combos], governing_max=hi[0], minimum=lo[1], governing_min=lo[0],
             combinations={n: v for n, v in combos})


# ------------------------------------------------------------------------------------- beams and sections
@calc("beam_formulas", D, "Beam moment, shear and deflection (standard cases)",
      "Maximum moment, shear and deflection for common single-span beam cases.",
      "ss_udl: M = wL^2/8, d = 5wL^4/384EI; ss_point_center: PL/4, PL^3/48EI; ss_point(a): Pab/L; cant_udl: wL^2/2, wL^4/8EI; "
      "cant_tip: PL, PL^3/3EI; fixed_udl: wL^2/12, wL^4/384EI; fixed_point_center: PL/8, PL^3/192EI",
      [I("case", "str", "ss_udl|ss_point_center|ss_point|cant_udl|cant_tip|fixed_udl|fixed_point_center", "support and load case"),
       I("load", "num", "N/m for udl cases, N for point cases", "w or P"), I("length_m", "num", "m", "span"),
       I("e_pa", "num", "Pa", "elastic modulus"), I("i_m4", "num", "m4", "second moment of area"),
       I("a_m", "num", "m", "load position from the left support (ss_point only)", 0.0)],
      "N m", "standard beam tables (AISC Manual Table 3-23)", "member demand and deflection checks",
      "linear elastic, prismatic; fixed_* values are end-fixity (perfect) cases, real connections are between these and ss_*; "
      "returns the largest of end or midspan moment",
      ("beam", "moment", "deflection", "shear", "span", "simply supported", "cantilever", "fixed"))
def beam_formulas(case: str, load: float, length_m: float, e_pa: float, i_m4: float, a_m: float) -> dict:
    positive(load=load, length_m=length_m, e_pa=e_pa, i_m4=i_m4)
    L, EI = length_m, e_pa * i_m4
    extra: dict = {}
    if case == "ss_udl":
        m, v, d = load * L ** 2 / 8, load * L / 2, 5 * load * L ** 4 / (384 * EI)
    elif case == "ss_point_center":
        m, v, d = load * L / 4, load / 2, load * L ** 3 / (48 * EI)
    elif case == "ss_point":
        need(0 < a_m < L, "a_m must be between 0 and L")
        a, b = a_m, L - a_m
        m = load * a * b / L
        v = load * max(a, b) / L
        bs = min(a, b)
        d = load * bs * (L * L - bs * bs) ** 1.5 / (9 * math.sqrt(3) * EI * L)
    elif case == "cant_udl":
        m, v, d = load * L ** 2 / 2, load * L, load * L ** 4 / (8 * EI)
    elif case == "cant_tip":
        m, v, d = load * L, load, load * L ** 3 / (3 * EI)
    elif case == "fixed_udl":
        m, v, d = load * L ** 2 / 12, load * L / 2, load * L ** 4 / (384 * EI)
        extra["m_midspan"] = load * L ** 2 / 24
    elif case == "fixed_point_center":
        m, v, d = load * L / 8, load / 2, load * L ** 3 / (192 * EI)
        extra["m_midspan"] = load * L / 8
    else:
        raise ValueError("unknown case")
    return R(m, "N m", [f"M_max = {g6(m)} N m; V_max = {g6(v)} N; deflection = {g6(d)} m = L/{g6(L / d)}"], v_max_n=v, deflection_m=d,
             span_over_deflection=L / d, **extra)


@calc("section_properties", D, "Section properties of simple shapes",
      "Area, second moment, elastic and plastic section modulus, radius of gyration.",
      "rect: I = b h^3/12, Z = b h^2/4; circle: I = pi d^4/64; hollow: I = pi (do^4 - di^4)/64; i_section: built-up doubly symmetric",
      [I("shape", "str", "rect|circle|hollow_circle|i_section", "shape"),
       I("dims", "list", "m (or mm, consistently)", "rect [b, h]; circle [d]; hollow_circle [do, di]; i_section [bf, tf, h, tw]")],
      "A (length^2)", "mechanics of materials", "hand properties for plates, bars, tubes, built-up girders", "output units follow the input length unit; I in length^4, S and Z in length^3", ("section", "moment of inertia", "section modulus", "area", "properties"))
def section_properties(shape: str, dims: list) -> dict:
    d = [float(x) for x in dims]
    need(all(x > 0 for x in d), "dimensions must be positive")
    if shape == "rect":
        need(len(d) == 2, "rect needs [b, h]")
        b, h = d
        a, i, s, z, c = b * h, b * h ** 3 / 12, b * h ** 2 / 6, b * h ** 2 / 4, h / 2
    elif shape == "circle":
        need(len(d) == 1, "circle needs [d]")
        a, i, s, z = math.pi * d[0] ** 2 / 4, math.pi * d[0] ** 4 / 64, math.pi * d[0] ** 3 / 32, d[0] ** 3 / 6
    elif shape == "hollow_circle":
        need(len(d) == 2 and d[1] < d[0], "hollow_circle needs [do, di] with di < do")
        do, di = d
        a, i = math.pi * (do ** 2 - di ** 2) / 4, math.pi * (do ** 4 - di ** 4) / 64
        s, z = i / (do / 2), (do ** 3 - di ** 3) / 6
    elif shape == "i_section":
        need(len(d) == 4 and 2 * d[1] < d[2] and d[3] < d[0], "i_section needs [bf, tf, h, tw] with 2 tf < h and tw < bf")
        bf, tf, h, tw = d
        hw = h - 2 * tf
        a = 2 * bf * tf + hw * tw
        i = (bf * h ** 3 - (bf - tw) * hw ** 3) / 12
        s = i / (h / 2)
        z = bf * tf * (h - tf) + tw * hw ** 2 / 4
    else:
        raise ValueError("unknown shape")
    return R(a, "length^2", [f"A = {g6(a)}, I = {g6(i)}, S = {g6(s)}, Z = {g6(z)}, r = {g6(math.sqrt(i / a))}"], i=i, s_elastic=s, z_plastic=z, r_gyration=math.sqrt(i / a))


@calc("bending_stress", D, "Flexural stress",
      "Bending stress from moment and section modulus, with utilisation against an allowable stress.",
      "sigma = M / S; utilisation = sigma / allowable",
      [I("m", "num", "force x length", "bending moment"), I("s", "num", "length^3", "elastic section modulus"),
       I("allowable", "num", "force/length^2", "allowable or yield stress (0 to skip)", 0.0)],
      "force/length^2", "mechanics of materials", "stress check of plates, bars, tubes", "keep units consistent: N mm with mm3 gives MPa", ("stress", "bending", "flexure", "utilisation"))
def bending_stress(m: float, s: float, allowable: float) -> dict:
    positive(s=s)
    sig = abs(m) / s
    out = {"utilisation": sig / allowable} if allowable > 0 else {}
    return R(sig, "force/length^2", [f"sigma = {g6(abs(m))} / {g6(s)} = {g6(sig)}"], **out)


@calc("euler_buckling", D, "Euler critical buckling load",
      "Elastic critical load of a slender column.",
      "Pcr = pi^2 E I / (K L)^2",
      [I("e_pa", "num", "Pa", "elastic modulus"), I("i_m4", "num", "m4", "second moment of area about the buckling axis"),
       I("length_m", "num", "m", "unsupported length"), I("k", "num", "-", "effective length factor (1.0 pinned-pinned, 0.5 fixed-fixed, 2.0 cantilever)", 1.0)],
      "N", "Euler", "slender columns, braces, struts", "elastic only: short columns are governed by yielding and inelastic buckling provisions (AISC E3)", ("buckling", "column", "euler", "slender", "brace"))
def euler_buckling(e_pa: float, i_m4: float, length_m: float, k: float) -> dict:
    positive(e_pa=e_pa, i_m4=i_m4, length_m=length_m, k=k)
    p = math.pi ** 2 * e_pa * i_m4 / (k * length_m) ** 2
    return R(p, "N", [f"Pcr = pi^2 * {g6(e_pa)} * {g6(i_m4)} / ({g6(k)} * {g6(length_m)})^2 = {g6(p)} N"])


# ------------------------------------------------------------------------------------- steel
@calc("steel_flexure_plastic", D, "Steel plastic flexural strength (braced, compact)",
      "Design flexural strength of a laterally braced compact section.",
      "phi Mn = phi Fy Zx, phi = 0.9 (LRFD)",
      [I("fy_mpa", "num", "MPa", "yield stress"), I("zx_mm3", "num", "mm3", "plastic section modulus"), I("phi", "num", "-", "resistance factor", 0.9)],
      "kN m", "AISC 360-16 Section F2 / F11 (yielding limit state)", "braced beams, plates, bars",
      "does NOT check lateral-torsional buckling or local buckling: verify unbraced length and compactness against the task's provisions",
      ("steel", "flexure", "aisc", "moment capacity", "plastic", "zx"))
def steel_flexure_plastic(fy_mpa: float, zx_mm3: float, phi: float) -> dict:
    positive(fy_mpa=fy_mpa, zx_mm3=zx_mm3, phi=phi)
    mn = phi * fy_mpa * zx_mm3 / 1e6
    return R(mn, "kN m", [f"phi Mn = {g6(phi)} * {g6(fy_mpa)} * {g6(zx_mm3)} / 1e6 = {g6(mn)} kN m"],
             ["lateral-torsional and local buckling are not checked"])


@calc("steel_shear_web", D, "Steel web shear strength",
      "Design shear strength of an I-shape or channel web.",
      "phi Vn = phi 0.6 Fy Aw Cv; Aw = d tw; phi = 1.0 for rolled I-shapes with h/tw <= 2.24 sqrt(E/Fy), else 0.9",
      [I("fy_mpa", "num", "MPa", "yield stress"), I("d_mm", "num", "mm", "overall depth"), I("tw_mm", "num", "mm", "web thickness"),
       I("cv", "num", "-", "web shear coefficient (1.0 for stocky webs)", 1.0), I("phi", "num", "-", "resistance factor", 1.0)],
      "kN", "AISC 360-16 Section G2", "beam end shear, connection design", "slender webs need Cv from G2.1 and stiffener checks", ("steel", "shear", "web", "aisc"))
def steel_shear_web(fy_mpa: float, d_mm: float, tw_mm: float, cv: float, phi: float) -> dict:
    positive(fy_mpa=fy_mpa, d_mm=d_mm, tw_mm=tw_mm, cv=cv, phi=phi)
    v = phi * 0.6 * fy_mpa * d_mm * tw_mm * cv / 1000.0
    return R(v, "kN", [f"phi Vn = {g6(phi)} * 0.6 * {g6(fy_mpa)} * {g6(d_mm * tw_mm)} * {g6(cv)} / 1000 = {g6(v)} kN"])


@calc("steel_tension", D, "Steel tension member strength",
      "Governing design tensile strength from yielding on the gross area and rupture on the net effective area.",
      "phi Pn = min(0.9 Fy Ag, 0.75 Fu Ae)",
      [I("fy_mpa", "num", "MPa", "yield stress"), I("fu_mpa", "num", "MPa", "ultimate stress"), I("ag_mm2", "num", "mm2", "gross area"),
       I("ae_mm2", "num", "mm2", "net effective area (net area x shear-lag factor U)")],
      "kN", "AISC 360-16 Section D2", "bracing, hangers, tie rods, connection plates", "block shear and bearing are separate limit states", ("steel", "tension", "yield", "rupture", "net area"))
def steel_tension(fy_mpa: float, fu_mpa: float, ag_mm2: float, ae_mm2: float) -> dict:
    positive(fy_mpa=fy_mpa, fu_mpa=fu_mpa, ag_mm2=ag_mm2, ae_mm2=ae_mm2)
    y, u = 0.9 * fy_mpa * ag_mm2 / 1000.0, 0.75 * fu_mpa * ae_mm2 / 1000.0
    return R(min(y, u), "kN", [f"yielding {g6(y)} kN, rupture {g6(u)} kN"], yielding_kn=y, rupture_kn=u)


@calc("fillet_weld_strength", D, "Fillet weld design strength",
      "Design strength of a fillet weld group of one orientation.",
      "phi Rn = phi (0.6 FEXX) (0.707 a) L (1 + 0.5 sin^1.5(theta)); phi = 0.75",
      [I("a_mm", "num", "mm", "fillet leg size"), I("length_mm", "num", "mm", "effective weld length"),
       I("fexx_mpa", "num", "MPa", "electrode classification strength (e.g. 482.6 for E70XX)"),
       I("theta_deg", "num", "degrees", "angle of the load to the weld axis (0 = longitudinal)", 0.0), I("phi", "num", "-", "resistance factor", 0.75)],
      "kN", "AISC 360-16 Section J2.4", "welded connections and brackets", "base metal strength, minimum size and maximum length provisions are separate checks", ("weld", "fillet", "steel", "connection", "aisc"))
def fillet_weld_strength(a_mm: float, length_mm: float, fexx_mpa: float, theta_deg: float, phi: float) -> dict:
    positive(a_mm=a_mm, length_mm=length_mm, fexx_mpa=fexx_mpa, phi=phi)
    kd = 1.0 + 0.5 * math.sin(math.radians(theta_deg)) ** 1.5
    r = phi * 0.6 * fexx_mpa * 0.707 * a_mm * length_mm * kd / 1000.0
    return R(r, "kN", [f"phi Rn = {g6(phi)} * 0.6 * {g6(fexx_mpa)} * 0.707 * {g6(a_mm)} * {g6(length_mm)} * {g6(kd)} / 1000 = {g6(r)} kN"])


@calc("bolt_shear_strength", D, "Bolt shear design strength",
      "Design shear strength of a bolt group.",
      "phi Rn = phi Fnv Ab n_planes n_bolts; phi = 0.75; Ab = pi d^2 / 4",
      [I("fnv_mpa", "num", "MPa", "nominal shear stress from the task's table (depends on grade and thread condition)"), I("d_mm", "num", "mm", "bolt diameter"),
       I("planes", "int", "-", "shear planes", 1), I("n_bolts", "int", "-", "number of bolts", 1), I("phi", "num", "-", "resistance factor", 0.75)],
      "kN", "AISC 360-16 Section J3.6", "bolted connections", "bearing, tear-out and slip-critical checks are separate", ("bolt", "shear", "connection", "steel"))
def bolt_shear_strength(fnv_mpa: float, d_mm: float, planes: int, n_bolts: int, phi: float) -> dict:
    positive(fnv_mpa=fnv_mpa, d_mm=d_mm, planes=planes, n_bolts=n_bolts, phi=phi)
    r = phi * fnv_mpa * math.pi * d_mm ** 2 / 4 * planes * n_bolts / 1000.0
    return R(r, "kN", [f"phi Rn = {g6(r)} kN"])


# ------------------------------------------------------------------------------------- concrete
@calc("rc_beam_flexure", D, "Reinforced concrete beam flexural strength",
      "Nominal and design moment of a singly reinforced rectangular section with a tension-control check.",
      "a = As fy / (0.85 f'c b); Mn = As fy (d - a/2); c = a/beta1; et = 0.003 (d - c)/c; phi = 0.9 if et >= 0.005",
      [I("as_mm2", "num", "mm2", "tension steel area"), I("fy_mpa", "num", "MPa", "steel yield"), I("fc_mpa", "num", "MPa", "concrete strength f'c"),
       I("b_mm", "num", "mm", "section width"), I("d_mm", "num", "mm", "effective depth"), I("phi", "num", "-", "strength reduction factor (0.9 if tension-controlled)", 0.9)],
      "kN m", "ACI 318-19 Chapter 22 (rectangular stress block)", "slab and beam capacity checks", "no compression steel, no minimum/maximum steel check: apply the task's provisions", ("concrete", "reinforced", "flexure", "aci", "beam", "slab", "moment"))
def rc_beam_flexure(as_mm2: float, fy_mpa: float, fc_mpa: float, b_mm: float, d_mm: float, phi: float) -> dict:
    positive(as_mm2=as_mm2, fy_mpa=fy_mpa, fc_mpa=fc_mpa, b_mm=b_mm, d_mm=d_mm, phi=phi)
    a = as_mm2 * fy_mpa / (0.85 * fc_mpa * b_mm)
    beta1 = 0.85 if fc_mpa <= 28 else max(0.65, 0.85 - 0.05 * (fc_mpa - 28) / 7.0)
    c = a / beta1
    need(c < d_mm, "section is over-reinforced beyond the section depth: the stress block exceeds d")
    et = 0.003 * (d_mm - c) / c
    mn = as_mm2 * fy_mpa * (d_mm - a / 2) / 1e6
    warn = [f"net tensile strain {g6(et)} < 0.005: not tension-controlled, phi below 0.9 applies"] if et < 0.005 else []
    return R(phi * mn, "kN m", [f"a = {g6(a)} mm; c = {g6(c)} mm; et = {g6(et)}", f"Mn = {g6(mn)} kN m; phi Mn = {g6(phi * mn)} kN m"], warn, mn_knm=mn, strain_t=et, a_mm=a)


@calc("rc_shear", D, "Reinforced concrete beam shear strength",
      "Concrete plus stirrup shear strength.",
      "Vc = 0.17 lambda sqrt(f'c) bw d; Vs = Av fyt d / s; phi Vn = phi (Vc + Vs); phi = 0.75",
      [I("fc_mpa", "num", "MPa", "f'c"), I("bw_mm", "num", "mm", "web width"), I("d_mm", "num", "mm", "effective depth"),
       I("av_mm2", "num", "mm2", "stirrup area per spacing (all legs)", 0.0), I("fyt_mpa", "num", "MPa", "stirrup yield", 420.0),
       I("s_mm", "num", "mm", "stirrup spacing (0 for none)", 0.0), I("lam", "num", "-", "lightweight factor", 1.0), I("phi", "num", "-", "strength reduction factor", 0.75)],
      "kN", "ACI 318-19 Section 22.5 (simplified Vc)", "beam and slab shear checks", "simplified Vc only; one-way slabs, axial load and size effect have separate provisions", ("concrete", "shear", "stirrup", "aci"))
def rc_shear(fc_mpa: float, bw_mm: float, d_mm: float, av_mm2: float, fyt_mpa: float, s_mm: float, lam: float, phi: float) -> dict:
    positive(fc_mpa=fc_mpa, bw_mm=bw_mm, d_mm=d_mm, fyt_mpa=fyt_mpa, lam=lam, phi=phi)
    vc = 0.17 * lam * math.sqrt(fc_mpa) * bw_mm * d_mm / 1000.0
    vs = av_mm2 * fyt_mpa * d_mm / s_mm / 1000.0 if s_mm > 0 and av_mm2 > 0 else 0.0
    cap = 0.66 * math.sqrt(fc_mpa) * bw_mm * d_mm / 1000.0
    warn = ["Vs exceeds 0.66 sqrt(f'c) bw d: section too small"] if vs > cap else []
    return R(phi * (vc + vs), "kN", [f"Vc = {g6(vc)} kN; Vs = {g6(vs)} kN"], warn, vc_kn=vc, vs_kn=vs)


# ------------------------------------------------------------------------------------- foundations and diaphragms
@calc("spread_footing_pressure", D, "Spread footing bearing pressure with moment",
      "Maximum and minimum soil pressure under a rectangular footing with axial load and moment about one axis.",
      "e = M/P; q = P/(BL) (1 +/- 6e/B) for e <= B/6; q_max = 2P / (3 L (B/2 - e)) beyond",
      [I("p", "num", "kN", "vertical load incl. footing and soil weight"), I("m", "num", "kN m", "moment about the axis parallel to L", 0.0),
       I("b_m", "num", "m", "footing dimension in the direction of the moment"), I("l_m", "num", "m", "other dimension")],
      "kPa", "foundation engineering (middle-third rule)", "bearing checks, overturning with soil", "uplift (e > B/6) means partial contact: check the allowable pressure and stability criteria in the task", ("footing", "bearing", "foundation", "soil pressure", "eccentric"))
def spread_footing_pressure(p: float, m: float, b_m: float, l_m: float) -> dict:
    positive(p=p, b_m=b_m, l_m=l_m)
    e = abs(m) / p
    need(e < b_m / 2, "eccentricity exceeds half the footing width: footing overturns")
    if e <= b_m / 6:
        qmax, qmin = p / (b_m * l_m) * (1 + 6 * e / b_m), p / (b_m * l_m) * (1 - 6 * e / b_m)
        warn: list[str] = []
    else:
        qmax, qmin = 2 * p / (3 * l_m * (b_m / 2 - e)), 0.0
        warn = [f"e = {g6(e)} m is outside the middle third (B/6 = {g6(b_m / 6)} m): partial contact"]
    return R(qmax, "kPa", [f"e = {g6(e)} m; q_max = {g6(qmax)} kPa; q_min = {g6(qmin)} kPa"], warn, q_min_kpa=qmin, eccentricity_m=e)


@calc("diaphragm_shear_chord", D, "Flexible diaphragm unit shear and chord force",
      "Unit shear at the diaphragm edge and chord force for a uniform lateral load, treating the diaphragm as a simple beam.",
      "v = w L / (2 B); T = C = w L^2 / (8 B)",
      [I("w", "num", "force/length", "uniform lateral line load along the span"), I("span_l", "num", "length", "diaphragm span between lateral supports"),
       I("depth_b", "num", "length", "diaphragm depth perpendicular to the span")],
      "force/length", "diaphragm design (AWC SDPWS, steel deck diaphragm manuals)", "roof deck and diaphragm checks", "openings and collector forces need extra analysis", ("diaphragm", "roof deck", "shear", "chord", "lateral"))
def diaphragm_shear_chord(w: float, span_l: float, depth_b: float) -> dict:
    positive(w=w, span_l=span_l, depth_b=depth_b)
    v = w * span_l / (2 * depth_b)
    t = w * span_l ** 2 / (8 * depth_b)
    return R(v, "force/length", [f"v = {g6(v)}; chord force = {g6(t)}"], chord_force=t, reaction=w * span_l / 2)


@calc("tributary_line_load", D, "Line load from an area load",
      "Convert an area load into a uniform line load on a supporting member.",
      "w = q * tributary_width",
      [I("q", "num", "force/area", "area load"), I("trib_width", "num", "length", "tributary width")],
      "force/length", "statics", "joist, beam and girder loads", "", ("tributary", "gravity", "line load", "dead", "live"))
def tributary_line_load(q: float, trib_width: float) -> dict:
    positive(q=q, trib_width=trib_width)
    return R(q * trib_width, "force/length", [f"w = {g6(q)} * {g6(trib_width)} = {g6(q * trib_width)}"])
