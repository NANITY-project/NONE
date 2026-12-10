"""The offline formula library. Everything here ships with the harness: standard library only, no network.

One module per field. Single-formula entries are declared with `formula()` (see _spec.py), which registers the
calculator and its worked example together. CALCULATORS.md at the repository root lists all of them.
"""
from . import civil, controls, coordination, electrical, general, mechanical, mechanical_design, robotics, solvers, structural  # noqa: F401
from . import cards, examples_solvers  # noqa: F401
