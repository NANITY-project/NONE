"""Pain meter: weighted score over deterministic checks. Checks outrank model opinion."""
from __future__ import annotations

from dataclasses import dataclass, field

from .checks import CheckResult


@dataclass
class PainReport:
    score: float
    hard_fail: list[CheckResult] = field(default_factory=list)
    soft_fail: list[CheckResult] = field(default_factory=list)
    thin: list[CheckResult] = field(default_factory=list)
    unverified: list[CheckResult] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.hard_fail

    @property
    def failing_names(self) -> set[str]:
        return {r.name for r in self.hard_fail + self.soft_fail}


def measure(results: list[CheckResult], hard_w: float = 10.0, soft_w: float = 1.0,
            thin_w: float = 0.5, min_margin: float = 0.02) -> PainReport:
    rep = PainReport(score=0.0)
    for r in results:
        if not r.verified:
            rep.unverified.append(r)
        elif not r.passed:
            (rep.hard_fail if r.hard else rep.soft_fail).append(r)
            rep.score += hard_w if r.hard else soft_w
        elif r.margin is not None and r.margin < min_margin:
            rep.thin.append(r)
            rep.score += thin_w
    return rep


def regressions(prev: list[CheckResult], curr: list[CheckResult]) -> list[str]:
    """Checks that passed before and fail now."""
    was_ok = {r.name for r in prev if r.passed and r.verified}
    return sorted(r.name for r in curr if not r.passed and r.verified and r.name in was_ok)
