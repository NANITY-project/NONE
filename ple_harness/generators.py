"""Generators that turn params into deliverables, with param-read tracking.

When a param changes, only generators that read it are re-run (assumption dependency graph).
"""
from __future__ import annotations

from typing import Callable

from .checks import CheckContext


class GeneratorRegistry:
    def __init__(self) -> None:
        self.fns: dict[str, Callable[[CheckContext], None]] = {}
        self.deps: dict[str, set[str]] = {}

    def add(self, name: str, fn: Callable[[CheckContext], None]) -> None:
        self.fns[name] = fn

    def run(self, ctx: CheckContext, names: list[str] | None = None) -> dict[str, str]:
        """Run generators; returns {name: error} for any that crashed."""
        errors: dict[str, str] = {}
        for name in names or list(self.fns):
            ctx.params.begin()
            try:
                self.fns[name](ctx)
            except Exception as e:
                errors[name] = repr(e)
            self.deps[name] = ctx.params.end()
        return errors

    def dependents(self, changed: set[str]) -> list[str]:
        out = []
        for name, deps in self.deps.items():
            if any(d == c or d.startswith(c + ".") or c.startswith(d + ".") for d in deps for c in changed):
                out.append(name)
        return out
