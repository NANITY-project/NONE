"""Engines: deterministic calculators (Engine 1, engineering) and geometry/CAD checks (Engine 2).

    from ple_harness.engines import value, require, call, search

Importing the package registers every calculator and method card. Switch off with PLE_ENGINES=0.
"""
from . import civil, electrical, general, mechanical, structural   # noqa: F401  (Engine 1)
from . import cad                                                   # noqa: F401  (Engine 2)
from . import civil_ext, cost, electrical_ext, mechanical_ext, structural_ext   # noqa: F401  (Engine 1, extended)
from . import cards, cards_ext                                      # noqa: F401
from . import examples_ext                                          # noqa: F401
from . import library                                               # noqa: F401  (offline formula library)
from .core import (CARDS, REGISTRY, EngineError, call, describe, disciplines, format_result, output, require,
                   search, value)

__all__ = ["CARDS", "REGISTRY", "EngineError", "call", "describe", "disciplines", "format_result", "output",
           "require", "search", "value"]
