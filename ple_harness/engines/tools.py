"""Model-facing tools for the engines, shared by the local Toolbox and the RemoteToolbox.

  engine_search(query)             find calculators and method cards (no query lists the disciplines)
  engine_call(name, args_json)     run one calculator or read one card; returns the value, steps and warnings

Switch everything off with PLE_ENGINES=0 (for ablation against the plain harness).
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Callable

from . import REGISTRY, call, describe, format_result, search
from .core import CARDS

ENGINE_TOOL_NAMES = {"engine_search", "engine_call"}


def enabled() -> bool:
    return os.environ.get("PLE_ENGINES", "1").strip().lower() not in ("0", "false", "no", "off")


def _spec(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required}}


ENGINE_SPECS = [
    _spec("engine_search",
          "Search the engineering engines: deterministic calculators (structural, civil, electrical, mechanical, robotics, controls, general units/margins) "
          "and CAD/geometry checks (dimension deviation, clearances, clashes, DXF and STL measurement), plus method cards that say "
          "which calculators to use in which situation. Empty query lists disciplines; an exact name returns full details.",
          {"query": {"type": "string", "description": "topic words, a discipline name, or an exact calculator/card name"}}, ["query"]),
    _spec("engine_call",
          "Run one engine calculator and get the value with its steps and warnings, so you do not do arithmetic by hand. "
          "Table values (ampacities, wind/seismic factors, soil parameters, roughness) are NOT built in: pass them from the task's documents. "
          "Use engine_search first for the exact name and input names. File inputs take a path in the task's files.",
          {"name": {"type": "string"}, "args_json": {"type": "string", "description": "JSON object of the calculator's inputs"}}, ["name", "args_json"]),
]

ENGINE_NOTE = (
    "ENGINES: engine_search / engine_call give you tested calculators for structural, civil, electrical and mechanical engineering "
    "and CAD geometry checks. Use them for every non-trivial calculation, unit conversion, table selection, margin and clearance, "
    "instead of mental arithmetic. They never supply code table values or standard editions: read those from the task's own documents "
    "and pass them in. Always cross-check an engine result against the units and magnitude you expect."
)


class EngineTools:
    """Dispatches engine tool calls. `fetch(path) -> Path` turns a task file path into a readable local file."""

    def __init__(self, fetch: Callable[[str], Path] | None = None):
        self.fetch = fetch
        self._tmp: tempfile.TemporaryDirectory | None = None

    def specs(self) -> list[dict]:
        return ENGINE_SPECS if enabled() else []

    def run(self, name: str, args: dict) -> str:
        if not enabled():
            return "ERROR: engines are switched off (PLE_ENGINES=0)"
        if name == "engine_search":
            return search(str(args.get("query", "")))
        if name == "engine_call":
            return self._call(str(args.get("name", "")), args.get("args_json", "{}"))
        return f"ERROR: unknown tool {name!r}"

    def _call(self, name: str, args_json) -> str:
        name = name.strip()
        if name in CARDS and name not in REGISTRY:
            return describe(name)
        try:
            args = json.loads(args_json) if isinstance(args_json, str) else dict(args_json or {})
        except (json.JSONDecodeError, TypeError, ValueError) as e:
            return f"ERROR: args_json is not a JSON object ({e})"
        if not isinstance(args, dict):
            return "ERROR: args_json must be a JSON object"
        calc = REGISTRY.get(name)
        if calc is not None:
            for i in calc.inputs:
                if i.type == "file" and i.name in args:
                    try:
                        args[i.name] = str(self._local(str(args[i.name])))
                    except Exception as e:   # missing file, unreadable path
                        return f"ERROR: cannot open {args[i.name]!r}: {e}"
        return format_result(call(name, args))

    def _local(self, path: str) -> Path:
        if self.fetch is None:
            return Path(path)
        return self.fetch(path)

    def make_tmp(self) -> Path:
        if self._tmp is None:
            self._tmp = tempfile.TemporaryDirectory(prefix="ple_engines_")
        return Path(self._tmp.name)
