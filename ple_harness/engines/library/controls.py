"""Linear control basics: second-order step response and Routh-Hurwitz stability."""
from __future__ import annotations

import math

from ..core import I, R, calc, g6, need, positive

D = "controls"


@calc("second_order_response", D, "Step response of a standard second-order system",
      "Overshoot, peak time, rise time and settling time from damping ratio and natural frequency.",
      "wd = wn sqrt(1-z^2); Mp = exp(-pi z / sqrt(1-z^2)); tp = pi/wd; tr = (pi - acos z)/wd (0 to 100 %); "
      "ts = 4/(z wn) (2 %) or 3/(z wn) (5 %)",
      [I("zeta", "num", "-", "damping ratio, between 0 and 1", lo=0.0, hi=1.0), I("wn", "num", "rad/s", "natural frequency")],
      "% (overshoot)", "Classical control theory", "controller specification checks",
      "underdamped, no zeros; settling times are envelope approximations",
      ("overshoot", "settling time", "damping", "step response", "controller"))
def second_order_response(zeta: float, wn: float) -> dict:
    positive(wn=wn, zeta=zeta)
    need(zeta < 1, "zeta must be below 1 (underdamped)")
    root = math.sqrt(1 - zeta ** 2)
    wd = wn * root
    mp = 100 * math.exp(-math.pi * zeta / root)
    tp, tr_ = math.pi / wd, (math.pi - math.acos(zeta)) / wd
    ts2, ts5 = 4 / (zeta * wn), 3 / (zeta * wn)
    return R(mp, "%", [f"Mp = {g6(mp)} %; tp = {g6(tp)} s; tr = {g6(tr_)} s; ts(2%) = {g6(ts2)} s"],
             peak_time_s=tp, rise_time_s=tr_, settling_2pct_s=ts2, settling_5pct_s=ts5, wd=wd)


@calc("routh_hurwitz", D, "Routh-Hurwitz stability test",
      "Number of right-half-plane roots of a characteristic polynomial.",
      "build the Routh array; sign changes in the first column = roots with positive real part",
      [I("coeffs", "list", "-", "polynomial coefficients, highest power first, e.g. [1, 2, 3, 4]")],
      "roots in the right half plane", "Routh-Hurwitz criterion", "closed-loop stability for a given gain",
      "a zero pivot or zero row is resolved by the usual epsilon / auxiliary-polynomial methods and is flagged: "
      "check for roots on the imaginary axis", ("routh", "stability", "characteristic equation", "poles"))
def routh_hurwitz(coeffs: list) -> dict:
    a = [float(x) for x in coeffs]
    need(len(a) >= 2 and a[0] != 0, "need at least two coefficients with a non-zero leading one")
    n = len(a) - 1
    width = n // 2 + 1
    rows = [(a[0::2] + [0.0] * width)[:width], (a[1::2] + [0.0] * width)[:width]]
    scale = max(abs(x) for x in a)
    eps, special = scale * 1e-9, False
    for i in range(1, n + 1):
        if i >= 2:
            p, q = rows[i - 2], rows[i - 1]
            rows.append([(q[0] * p[j + 1] - p[0] * q[j + 1]) / q[0] if j + 1 < width else 0.0 for j in range(width)])
        row = rows[i]
        if all(abs(x) <= eps for x in row):          # zero row: derivative of the auxiliary polynomial
            order = n - i + 1
            rows[i] = [rows[i - 1][j] * max(order - 2 * j, 0) for j in range(width)]
            special = True
        if abs(rows[i][0]) <= eps:
            rows[i][0] = eps
            special = True
    first = [r[0] for r in rows[: n + 1]]
    changes = sum(1 for x, y in zip(first, first[1:]) if x * y < 0)
    warn = ["zero pivot or zero row: roots may lie on the imaginary axis (marginal stability)"] if special else []
    return R(changes, "roots in RHP", [f"first column: {[float(g6(x)) for x in first]}"], warnings=warn,
             stable=changes == 0 and not special, marginal_possible=special, first_column=first)
