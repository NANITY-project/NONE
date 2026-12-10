"""Compact declaration of one formula: calculator plus worked example in a single call.

Inputs: P = must be > 0, Z = must be >= 0, A = any sign, L = list.
The function returns the value, or (value, {named outputs}).
"""
from __future__ import annotations

from ..core import REQUIRED, I, R, calc, g6, nonneg, positive
from ..examples import Example, _add


def _input(kind):
    def make(name, unit, desc, default=REQUIRED):
        return kind, I(name, "list" if kind == "L" else "num", unit, desc, default)
    return make


P, Z, A, L = _input("P"), _input("Z"), _input("A"), _input("L")


def formula(name, discipline, title, text, inputs, unit, source, tags, fn, example, caveats=""):
    """`example` is (problem, args, expected value, hand calculation)."""
    specs = [i for _, i in inputs]

    def run(**kw):
        for kind, i in inputs:
            if kind == "P":
                positive(**{i.name: kw[i.name]})
            elif kind == "Z":
                nonneg(**{i.name: kw[i.name]})
        out = fn(**kw)
        value, extra = out if isinstance(out, tuple) else (out, {})
        return R(value, unit, [f"{text}  ->  {g6(value)} {unit}"], **extra)

    calc(name, discipline, title, title + ".", text, specs, unit, source, title.lower(),
         caveats or "check the form and factors against the task's own documents", tuple(tags.split(", ")))(run)
    problem, args, expect, hand = example
    _add(Example(name, problem, args, expect, unit, hand=hand))
