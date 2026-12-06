"""Check framework: results, registry, dependency-aware re-running."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .params import ParamStore


@dataclass
class CheckContext:
    workdir: Path
    params: ParamStore

    def path(self, rel: str) -> Path:
        return self.workdir / rel


@dataclass
class CheckResult:
    name: str = ""
    passed: bool = True
    hard: bool = True            # hard constraint vs soft preference
    margin: float | None = None  # relative margin to the limit (>=0 is OK)
    detail: str = ""
    verified: bool = True        # False -> goes to the "unverified" bucket
    params_used: list[str] = field(default_factory=list)


@dataclass
class Spec:
    name: str
    fn: Callable[[CheckContext], CheckResult]
    hard: bool = True


class Registry:
    def __init__(self) -> None:
        self.specs: dict[str, Spec] = {}
        self.deps: dict[str, set[str]] = {}

    def add(self, name: str, fn: Callable[[CheckContext], CheckResult], hard: bool = True) -> None:
        self.specs[name] = Spec(name, fn, hard)

    def run(self, ctx: CheckContext, names: list[str] | None = None) -> list[CheckResult]:
        out: list[CheckResult] = []
        for name in names or list(self.specs):
            spec = self.specs[name]
            ctx.params.begin()
            try:
                r = spec.fn(ctx)
            except Exception as e:  # a crashing check is a failing check
                r = CheckResult(passed=False, detail=f"check crashed: {e!r}")
            used = ctx.params.end()
            r.name = name
            r.hard = spec.hard
            r.params_used = sorted(used)
            self.deps[name] = used
            out.append(r)
        return out

    def dependents(self, changed_params: set[str]) -> list[str]:
        return [n for n, d in self.deps.items() if d & changed_params]
