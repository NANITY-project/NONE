"""Units, magnitude bounds, calibration and two-method cross-checks."""
from __future__ import annotations

from typing import Callable

from .checks import CheckResult


def to_si(value: float, unit: str) -> float:
    """Convert to SI base units with pint. Raises if pint is missing."""
    import pint
    ureg = pint.UnitRegistry()
    return (value * ureg(unit)).to_base_units().magnitude


def check_magnitudes(values: dict[str, float], bounds: dict[str, tuple[float, float]]) -> CheckResult:
    """Order-of-magnitude bounds per quantity (catches 1000x slips)."""
    bad = []
    for k, (lo, hi) in bounds.items():
        if k not in values:
            bad.append(f"{k} not reported")
        elif not (lo <= values[k] <= hi):
            bad.append(f"{k}={values[k]:.4g} outside [{lo:.4g}, {hi:.4g}]")
    return CheckResult(passed=not bad, detail="; ".join(bad) or "ok")


def calibrate(solver: Callable[..., float], known_cases: list[tuple[tuple, float]],
              rel_tol: float = 0.01) -> CheckResult:
    """Run a solver on known-answer cases before trusting it on the design."""
    bad = []
    for args, expected in known_cases:
        got = solver(*args)
        if abs(got - expected) > rel_tol * max(abs(expected), 1e-12):
            bad.append(f"{args}: got {got:.6g}, expected {expected:.6g}")
    return CheckResult(passed=not bad, detail="solver failed calibration: " + "; ".join(bad) if bad else "ok")


def cross_check(analytic: float, numeric: float, rel_tol: float = 0.05) -> CheckResult:
    err = abs(analytic - numeric) / max(abs(analytic), 1e-12)
    return CheckResult(passed=err <= rel_tol, margin=(rel_tol - err) / rel_tol,
                       detail=f"analytic {analytic:.6g} vs numeric {numeric:.6g} (err {err:.1%})")


def limit_check(demand: float, capacity: float, min_margin: float = 0.0) -> CheckResult:
    """Report the margin, not just pass/fail: margin = capacity/demand - 1."""
    margin = capacity / max(abs(demand), 1e-12) - 1.0
    return CheckResult(passed=margin >= min_margin, margin=margin,
                       detail=f"demand {demand:.6g}, capacity {capacity:.6g}, margin {margin:.1%}")
