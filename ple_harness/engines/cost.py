"""Cost, life-cycle and curve-fitting helpers used by every discipline.

Rates, unit costs, escalation and discount rates are inputs from the task's own documents; nothing is stored here.
"""
from __future__ import annotations

import math

from .core import I, R, calc, g6, need, nonneg, positive

D = "general"


@calc("life_cycle_cost", D, "Present-value life-cycle cost",
      "Capital + present value of annual costs (with optional escalation) + replacements - salvage, and the equivalent annual cost.",
      "PV_annual = sum_{t=1..N} A (1+e)^t / (1+r)^t (or (1+e)^(t-1) if first_payment_escalated is false); "
      "PV_replacement = cost / (1+r)^year; PV_salvage = salvage / (1+r)^N; EAC = PV r / (1 - (1+r)^-N)",
      [I("capital", "num", "currency", "first cost at year 0"),
       I("annual_cost", "num", "currency/yr", "recurring annual cost in year-0 money (energy, maintenance, water ...)"),
       I("years", "int", "yr", "study period N", lo=1, hi=100),
       I("discount_rate", "num", "-", "annual discount rate as a FRACTION (0.05, not 5)", lo=0.0, hi=0.4),
       I("escalation", "num", "-", "annual escalation of the recurring cost as a fraction", 0.0, lo=-0.2, hi=0.3),
       I("replacements", "list", "[[year, cost], ...]", "one-off replacement costs, each as the money amount in that year", []),
       I("salvage", "num", "currency", "residual value at the end of year N (money of year N)", 0.0),
       I("first_payment_escalated", "bool", "-", "true: year-t cost is A(1+e)^t; false: A(1+e)^(t-1)", True)],
      "currency", "engineering economics (present worth; NIST Handbook 135 style)",
      "equipment selection by 20-30 year life-cycle cost, plant comparisons",
      "use the discount rate, escalation, study period, end-of-year timing and what is included (energy, water, maintenance) exactly "
      "as the task states; real versus nominal rates must not be mixed",
      ("life cycle", "lcc", "present value", "present worth", "npv", "discount", "escalation", "cost", "equivalent annual"))
def life_cycle_cost(capital: float, annual_cost: float, years: int, discount_rate: float, escalation: float,
                    replacements: list, salvage: float, first_payment_escalated: bool) -> dict:
    nonneg(capital=capital, annual_cost=annual_cost)
    need(years >= 1, "years must be >= 1")
    need(discount_rate > -1 and escalation > -1, "rates must be > -1")
    r, e = discount_rate, escalation
    pv_annual = 0.0
    for t in range(1, years + 1):
        cost_t = annual_cost * (1 + e) ** (t if first_payment_escalated else t - 1)
        pv_annual += cost_t / (1 + r) ** t
    pv_rep, lines = 0.0, []
    for row in replacements:
        need(len(row) == 2, "each replacement must be [year, cost]")
        y, c = float(row[0]), float(row[1])
        need(0 < y <= years, f"replacement year {g6(y)} must be within 1..{years}")
        pv_rep += c / (1 + r) ** y
        lines.append(f"replacement year {g6(y)}: {g6(c)} / (1+r)^{g6(y)} = {g6(c / (1 + r) ** y)}")
    pv_salvage = salvage / (1 + r) ** years
    total = capital + pv_annual + pv_rep - pv_salvage
    eac = total / years if r == 0 else total * r / (1 - (1 + r) ** -years)
    return R(total, "currency",
             [f"PV annual = {g6(pv_annual)}"] + lines + [f"PV salvage = {g6(pv_salvage)}", f"total = {g6(total)}; equivalent annual cost = {g6(eac)}"],
             pv_annual=pv_annual, pv_replacements=pv_rep, pv_salvage=pv_salvage, equivalent_annual_cost=eac)


@calc("annual_energy_cost", D, "Annual energy use and cost of a load",
      "Energy per year and its cost from power, operating hours, load factor and tariff.",
      "E = P x hours x load_factor; cost = E x rate",
      [I("power_kw", "num", "kW", "rated input (electrical) power"), I("hours", "num", "h/yr", "operating hours per year", lo=0, hi=8784),
       I("rate_per_kwh", "num", "currency/kWh", "energy price"),
       I("load_factor", "num", "-", "average fraction of rated power while running", 1.0, lo=0, hi=1.0)],
      "currency/yr", "definition", "operating-cost term of a life-cycle comparison",
      "demand charges and time-of-use tariffs are not included; add them separately if the task has them",
      ("energy cost", "operating cost", "kwh", "tariff", "annual"))
def annual_energy_cost(power_kw: float, hours: float, rate_per_kwh: float, load_factor: float) -> dict:
    nonneg(power_kw=power_kw, hours=hours, rate_per_kwh=rate_per_kwh, load_factor=load_factor)
    kwh = power_kw * hours * load_factor
    return R(kwh * rate_per_kwh, "currency/yr", [f"E = {g6(power_kw)} x {g6(hours)} x {g6(load_factor)} = {g6(kwh)} kWh"], energy_kwh=kwh)


@calc("cost_estimate", D, "Cost estimate from quantities and unit costs",
      "Sum of quantity x unit cost lines, then percentage markups (overhead, profit, contingency, tax).",
      "subtotal = sum(q_i u_i); additive: total = subtotal (1 + sum m_j); compound: total = subtotal prod(1 + m_j)",
      [I("items", "list", "[[qty, unit_cost], ...] or [[label, qty, unit_cost], ...]", "cost lines"),
       I("markups", "list", "fractions", "markup fractions, e.g. [0.10, 0.05]", []),
       I("compound", "bool", "-", "true: markups multiply one after another; false: they add", False)],
      "currency", "definition", "unit-price cost estimates, bond figures, bid tabulations",
      "the task's cost rules decide additive or compound markups, rounding, and which items are included; quantities and unit costs "
      "must use the same unit",
      ("cost estimate", "unit price", "quantity", "bond", "markup", "contingency", "bid"))
def cost_estimate(items: list, markups: list, compound: bool) -> dict:
    need(items, "items is empty")
    sub, lines = 0.0, []
    for row in items:
        need(len(row) in (2, 3), "each item must be [qty, unit_cost] or [label, qty, unit_cost]")
        label = row[0] if len(row) == 3 else f"line {len(lines) + 1}"
        q, u = float(row[-2]), float(row[-1])
        nonneg(qty=q, unit_cost=u)
        sub += q * u
        lines.append(f"{label}: {g6(q)} x {g6(u)} = {g6(q * u)}")
    ms = [float(m) for m in markups]
    need(all(-1 < m < 5 for m in ms), "markups must be fractions (0.10 for 10 percent)")
    if compound:
        total = sub
        for m in ms:
            total *= 1 + m
    else:
        total = sub * (1 + sum(ms))
    return R(total, "currency", lines + [f"subtotal = {g6(sub)}; total = {g6(total)}"], subtotal=sub, markup_amount=total - sub)


@calc("poly_fit_quadratic", D, "Quadratic through three points",
      "Fit y = a0 + a1 x + a2 x^2 exactly through three data points and evaluate it (pump curves, efficiency curves, rating curves).",
      "Lagrange / Cramer solution for a0, a1, a2; value = y(x_eval)",
      [I("points", "list", "[[x, y], [x, y], [x, y]]", "exactly three points with distinct x"), I("x_eval", "num", "x unit", "x at which to evaluate")],
      "y unit", "polynomial interpolation", "turn a three-point datasheet curve (e.g. pump head vs flow) into coefficients for pump_operating_point",
      "a quadratic through three points can behave badly outside the data range; check the result against the datasheet",
      ("curve fit", "pump curve", "quadratic", "polynomial", "coefficients", "interpolation"))
def poly_fit_quadratic(points: list, x_eval: float) -> dict:
    need(len(points) == 3 and all(len(p) == 2 for p in points), "points must be three [x, y] pairs")
    (x1, y1), (x2, y2), (x3, y3) = [(float(p[0]), float(p[1])) for p in points]
    need(len({x1, x2, x3}) == 3, "the three x values must be distinct")
    d12, d13, d23 = x1 - x2, x1 - x3, x2 - x3
    a2 = y1 / (d12 * d13) - y2 / (d12 * d23) + y3 / (d13 * d23)
    a1 = (y1 - y2) / d12 - a2 * (x1 + x2)
    a0 = y1 - a1 * x1 - a2 * x1 * x1
    y = a0 + a1 * x_eval + a2 * x_eval ** 2
    warn = [] if min(x1, x2, x3) <= x_eval <= max(x1, x2, x3) else ["x_eval is outside the three data points: extrapolation"]
    return R(y, "y unit", [f"y = {g6(a0)} + {g6(a1)} x + {g6(a2)} x^2"], warnings=warn, a0=a0, a1=a1, a2=a2)
