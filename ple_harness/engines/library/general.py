"""General maths used across fields, and basic signals."""
import math

from ..core import need
from ._spec import A, L, P, Z, formula

D = "general"


def _stats(values):
    need(len(values) >= 2, "need at least two values")
    v = [float(x) for x in values]
    m = sum(v) / len(v)
    s = math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))
    return m, {"std_sample": s, "min": min(v), "max": max(v), "n": len(v)}


formula("statistics_summary", D, "Mean, sample standard deviation and range", "s = sqrt(sum (x-m)^2/(n-1))",
        [L("values", "-", "numbers")], "- (mean)", "Statistics", "average, standard deviation, test results", _stats,
        ("2, 4, 6", {"values": [2, 4, 6]}, 4.0, "12/3"))


def _fit(points):
    need(len(points) >= 2, "need at least two points")
    n = len(points)
    mx, my = sum(p[0] for p in points) / n, sum(p[1] for p in points) / n
    sxx = sum((p[0] - mx) ** 2 for p in points)
    need(sxx > 0, "x values must differ")
    b = sum((p[0] - mx) * (p[1] - my) for p in points) / sxx
    return b, {"intercept": my - b * mx}


formula("linear_regression", D, "Least-squares straight line", "slope = Sxy/Sxx",
        [L("points", "[x, y]", "data points")], "- (slope)", "Least squares", "regression, fit, trend", _fit,
        ("(0,1) (1,3) (2,5)", {"points": [[0, 1], [1, 3], [2, 5]]}, 2.0, "y = 2x + 1"))
formula("combined_uncertainty", D, "Root-sum-square of independent uncertainties", "u = sqrt(sum u_i^2)",
        [L("components", "-", "standard uncertainties"), P("k", "-", "coverage factor", 1.0)], "same as input", "GUM",
        "uncertainty, rss, measurement",
        lambda components, k: k * math.sqrt(sum(float(c) ** 2 for c in components)),
        ("3 and 4", {"components": [3, 4]}, 5.0, "sqrt 25"))
formula("simple_payback", D, "Simple payback and return", "years = capital / annual saving",
        [P("capital", "currency", "added cost"), P("annual_saving", "currency/year", "saving")], "years", "Engineering economics",
        "payback, roi", lambda capital, annual_saving: capital / annual_saving,
        ("50000 saving 12500", {"capital": 50000, "annual_saving": 12500}, 4.0, "50000/12500"))
formula("rc_low_pass", "controls", "First-order RC low-pass response", "fc = 1/(2 pi R C); |H| = 1/sqrt(1+(f/fc)^2)",
        [P("r", "ohm", "resistance"), P("c", "F", "capacitance"), Z("f", "Hz", "evaluation frequency", 0.0)], "Hz (cutoff)",
        "Circuit theory", "filter, low pass, cutoff, signal",
        lambda r, c, f: (1 / (2 * math.pi * r * c), {
            "gain": 1 / math.hypot(1, f * 2 * math.pi * r * c), "phase_deg": -math.degrees(math.atan(f * 2 * math.pi * r * c))}),
        ("1 k, 1 uF", {"r": 1000, "c": 1e-6}, 159.15494, "1000/(2 pi)"))
formula("decibel_ratio", "controls", "Amplitude or power ratio in decibels", "dB = k log10(out/in), k = 20 amplitude, 10 power",
        [P("out", "-", "output"), P("in_", "-", "input"), P("k", "-", "20 or 10", 20.0)], "dB", "Definition",
        "decibel, gain, attenuation", lambda out, in_, k: k * math.log10(out / in_),
        ("10:1 amplitude", {"out": 10, "in_": 1}, 20.0, "20 x 1"))
formula("ziegler_nichols_pid", "controls", "PID gains from ultimate gain and period", "Kp = 0.6 Ku; Ti = Tu/2; Td = Tu/8",
        [P("ku", "-", "ultimate gain"), P("tu", "s", "ultimate period")], "- (Kp)", "Ziegler-Nichols closed-loop rules",
        "pid, tuning, ziegler", lambda ku, tu: (0.6 * ku, {"ti_s": tu / 2, "td_s": tu / 8, "ki": 1.2 * ku / tu, "kd": 0.075 * ku * tu}),
        ("Ku 10, Tu 2", {"ku": 10, "tu": 2}, 6.0, "0.6 x 10"), "a starting point only")
formula("first_order_step", "controls", "First-order step response", "y = K A (1 - e^(-t/tau))",
        [A("gain", "-", "static gain"), A("step", "-", "step size"), P("tau", "s", "time constant"), Z("t", "s", "time")],
        "- (output)", "Linear systems", "time constant, step response, thermal lag",
        lambda gain, step, tau, t: (gain * step * (1 - math.exp(-t / tau)), {"settling_2pct_s": -tau * math.log(0.02)}),
        ("one time constant", {"gain": 1, "step": 100, "tau": 5, "t": 5}, 63.212056, "100 (1 - 1/e)"))
