"""Calculator registry shared by both engines.

A calculator is a plain function that takes keyword arguments in the units listed in its `inputs` and
returns `R(...)`: a value, its unit, a trace of the formula steps, and any warnings. The registry knows
each calculator's inputs, formula, source and "applies when" note, so the model can search it and the
harness can call it without importing anything discipline specific.

Design rules (they are what keeps the engines trustworthy):
  * A calculator holds a FORMULA, never a code table. Table values (ampacities, wind factors, soil
    properties, standard sizes) are inputs that come from the task's own documents.
  * Every input has an explicit unit; output has a unit. No hidden conversions.
  * Anything that depends on an edition of a standard says so in `caveats`.
  * Standard library only: verifiers run in a restricted interpreter.
"""
from __future__ import annotations

import difflib
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable

REQUIRED: Any = ...          # marker: input has no default


class EngineError(Exception):
    """Raised by `value()` / `require()` when a calculator call fails (for use inside verifier scripts)."""


@dataclass(frozen=True)
class I:
    """One calculator input."""
    name: str
    type: str                # num | int | str | list | bool
    unit: str
    desc: str
    default: Any = REQUIRED
    lo: float | None = None      # plausible range; an input outside it is flagged, not refused (a range is a judgment)
    hi: float | None = None

    @property
    def required(self) -> bool:
        return self.default is REQUIRED

    def bounds(self) -> tuple[float | None, float | None]:
        """Explicit lo/hi, else the range any value in this unit must lie in (a percentage, a fraction, an angle)."""
        if self.lo is not None or self.hi is not None:
            return self.lo, self.hi
        return UNIT_BOUNDS.get(self.unit.strip().lower(), (None, None))

    def range_warning(self, value: Any) -> str | None:
        lo, hi = self.bounds()
        if self.type not in ("num", "int") or isinstance(value, bool):
            return None
        if (lo is not None and value < lo) or (hi is not None and value > hi):
            return (f"input {self.name} = {value:g} {self.unit} is outside the plausible range "
                    f"[{'-inf' if lo is None else f'{lo:g}'}, {'inf' if hi is None else f'{hi:g}'}] {self.unit}: "
                    "check the value and its unit against the source")
        return None


# Ranges that follow from the unit itself; per-input lo/hi on `I` covers the rest.
UNIT_BOUNDS: dict[str, tuple[float | None, float | None]] = {
    "%": (0.0, 100.0), "percent": (0.0, 100.0), "-": (None, None),
    "deg": (-360.0, 360.0), "degree": (-360.0, 360.0), "degrees": (-360.0, 360.0),
    "k": (0.0, None), "kelvin": (0.0, None),
}


@dataclass
class Calc:
    name: str
    discipline: str
    title: str
    summary: str
    formula: str
    inputs: list[I]
    unit: str
    source: str
    applies: str
    caveats: str
    tags: tuple[str, ...]
    fn: Callable[..., dict]

    def signature(self) -> str:
        parts = []
        for i in self.inputs:
            d = "" if i.required else f" = {i.default!r}"
            parts.append(f"{i.name} [{i.type}, {i.unit}]{d}")
        return ", ".join(parts)

    def bind(self, args: dict) -> tuple[dict, list[str]]:
        """Validate and coerce arguments. Returns (clean kwargs, errors)."""
        errs: list[str] = []
        clean: dict[str, Any] = {}
        known = {i.name: i for i in self.inputs}
        for k in args:
            if k not in known:
                close = difflib.get_close_matches(k, list(known), n=1)
                errs.append(f"unknown input {k!r}" + (f" (did you mean {close[0]!r}?)" if close else ""))
        for i in self.inputs:
            if i.name not in args:
                if i.required:
                    errs.append(f"missing input {i.name!r} [{i.type}, {i.unit}]: {i.desc}")
                else:
                    clean[i.name] = i.default
                continue
            v = args[i.name]
            try:
                clean[i.name] = _coerce(v, i.type)
            except (ValueError, TypeError) as e:
                errs.append(f"input {i.name!r} {e}")
        return clean, errs


@dataclass
class Card:
    """A method-selection note: which calculators to use in which situation, in what order."""
    name: str
    discipline: str
    title: str
    when: str
    steps: list[str]
    uses: list[str]
    watch: list[str] = field(default_factory=list)
    tags: tuple[str, ...] = ()


REGISTRY: dict[str, Calc] = {}
CARDS: dict[str, Card] = {}


# ----------------------------------------------------------------------------------------- helpers
def _coerce(v: Any, typ: str) -> Any:
    if typ == "num":
        if isinstance(v, bool):
            raise ValueError("must be a number")
        x = float(v)
        if math.isnan(x) or math.isinf(x):
            raise ValueError("must be a finite number")
        return x
    if typ == "int":
        x = float(v)
        if x != int(x):
            raise ValueError("must be a whole number")
        return int(x)
    if typ == "bool":
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "y")
        return bool(v)
    if typ in ("str", "file"):
        return str(v)
    if typ == "list":
        if isinstance(v, str):
            v = json.loads(v)
        if not isinstance(v, (list, tuple)):
            raise ValueError("must be a list")
        return list(v)
    raise ValueError(f"unsupported type {typ}")


def R(value: Any, unit: str, trace: list[str] | None = None, warnings: list[str] | None = None,
      **outputs: Any) -> dict:
    """Standard calculator result."""
    return {"value": value, "unit": unit, "outputs": outputs, "trace": trace or [], "warnings": warnings or []}


def need(cond: bool, msg: str) -> None:
    if not cond:
        raise ValueError(msg)


def positive(**kw: float) -> None:
    for k, v in kw.items():
        if not v > 0:
            raise ValueError(f"{k} must be > 0 (got {v})")


def nonneg(**kw: float) -> None:
    for k, v in kw.items():
        if v < 0:
            raise ValueError(f"{k} must be >= 0 (got {v})")


def g6(x: Any) -> str:
    """Compact number formatting for traces."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return str(x)
    if x == 0:
        return "0"
    if abs(x) >= 1e6 or abs(x) < 1e-3:
        return f"{x:.5g}"
    return f"{x:.6g}"


def calc(name: str, discipline: str, title: str, summary: str, formula: str, inputs: list[I], unit: str,
         source: str, applies: str = "", caveats: str = "", tags: tuple[str, ...] = ()):
    """Decorator that registers a calculator."""
    def deco(fn: Callable[..., dict]) -> Callable[..., dict]:
        if name in REGISTRY:
            raise RuntimeError(f"duplicate calculator {name}")
        REGISTRY[name] = Calc(name, discipline, title, summary, formula, inputs, unit, source, applies,
                              caveats, tuple(tags), fn)
        return fn
    return deco


def card(name: str, discipline: str, title: str, when: str, steps: list[str], uses: list[str],
         watch: list[str] | None = None, tags: tuple[str, ...] = ()) -> None:
    if name in CARDS or name in REGISTRY:
        raise RuntimeError(f"duplicate name {name}")
    CARDS[name] = Card(name, discipline, title, when, steps, uses, watch or [], tuple(tags))


# ----------------------------------------------------------------------------------------- calling
def call(name: str, args: dict | None = None) -> dict:
    """Call a calculator. Never raises: errors come back as {"error": ...} so the model can fix its call."""
    c = REGISTRY.get(name)
    if c is None:
        close = difflib.get_close_matches(name, list(REGISTRY), n=3)
        return {"error": f"unknown calculator {name!r}", "did_you_mean": close}
    clean, errs = c.bind(args or {})
    if errs:
        return {"error": "; ".join(errs), "inputs": c.signature()}
    try:
        res = c.fn(**clean)
    except Exception as e:     # tool boundary: whatever goes wrong (bad file, bad math) goes back to the model, never crashes the run
        return {"error": f"{type(e).__name__}: {e}", "inputs": c.signature()}
    res["calculator"] = name
    res["inputs_used"] = {k: v for k, v in clean.items()}
    flags = [w for i in c.inputs if (w := i.range_warning(clean.get(i.name))) is not None]
    if flags:
        res["warnings"] = list(res.get("warnings") or []) + flags
    return res


def require(name: str, **kwargs: Any) -> dict:
    """Like `call` but raises EngineError on failure. Handy inside verifier scripts."""
    res = call(name, kwargs)
    if "error" in res:
        raise EngineError(f"{name}: {res['error']}")
    return res


def value(name: str, **kwargs: Any) -> Any:
    """The main numeric result of a calculator, or EngineError."""
    return require(name, **kwargs)["value"]


def output(name: str, key: str, **kwargs: Any) -> Any:
    """One named secondary output of a calculator, or EngineError."""
    res = require(name, **kwargs)
    if key not in res["outputs"]:
        raise EngineError(f"{name} has no output {key!r}; has {sorted(res['outputs'])}")
    return res["outputs"][key]


# ----------------------------------------------------------------------------------------- rendering
def format_result(res: dict) -> str:
    if "error" in res:
        lines = [f"ERROR: {res['error']}"]
        if res.get("inputs"):
            lines.append(f"inputs: {res['inputs']}")
        if res.get("did_you_mean"):
            lines.append("did you mean: " + ", ".join(res["did_you_mean"]))
        return "\n".join(lines)
    v = res["value"]
    head = f"{res['calculator']}: " + (f"{g6(v)} {res['unit']}" if isinstance(v, (int, float)) and not isinstance(v, bool)
                                        else f"{json.dumps(v, default=str)} {res['unit']}".strip())
    lines = [head]
    for k, ov in res.get("outputs", {}).items():
        lines.append(f"  {k} = {_render(ov)}")
    if res.get("trace"):
        lines.append("steps:")
        lines += [f"  {t}" for t in res["trace"]]
    for w in res.get("warnings", []):
        lines.append(f"WARNING: {w}")
    return "\n".join(lines)


def _render(v: Any) -> str:
    if isinstance(v, float):
        return g6(v)
    if isinstance(v, (list, dict)):
        s = json.dumps(v, default=str)
        return s if len(s) < 600 else s[:600] + "..."
    return str(v)


MAX_SEARCH_EXAMPLES = 3


def _examples(name: str, limit: int) -> str:
    from .examples import render_for      # lazy: examples.py is pure data and imports nothing from here
    return render_for(name, limit)


# ----------------------------------------------------------------------------------------- search
def _tokens(text: str) -> list[str]:
    out = []
    for t in re.split(r"[^a-z0-9]+", text.lower()):
        if not t:
            continue
        out.append(t[:-1] if len(t) > 3 and t.endswith("s") else t)
    return out


def disciplines() -> dict[str, int]:
    d: dict[str, int] = {}
    for c in list(REGISTRY.values()) + list(CARDS.values()):
        d[c.discipline] = d.get(c.discipline, 0) + 1
    return dict(sorted(d.items()))


def describe(name: str) -> str:
    if name in REGISTRY:
        c = REGISTRY[name]
        lines = [f"{c.name} ({c.discipline}): {c.title}", c.summary, f"formula: {c.formula}",
                 f"inputs: {c.signature()}", f"output: {c.unit}", f"source: {c.source}"]
        if c.applies:
            lines.append(f"use when: {c.applies}")
        if c.caveats:
            lines.append(f"caveats: {c.caveats}")
        lines.append("call with engine_call(name, args_json) using exactly these input names.")
        shown = _examples(name, 2)
        if shown:
            lines.append(shown)
        return "\n".join(lines)
    if name in CARDS:
        k = CARDS[name]
        lines = [f"{k.name} ({k.discipline}): {k.title}", f"use when: {k.when}", "steps:"]
        lines += [f"  {n}. {s}" for n, s in enumerate(k.steps, 1)]
        if k.uses:
            lines.append("calculators: " + ", ".join(k.uses))
        if k.watch:
            lines.append("watch out:")
            lines += [f"  - {w}" for w in k.watch]
        return "\n".join(lines)
    return f"no calculator or card named {name!r}"


def search(query: str, limit: int = 8) -> str:
    q = (query or "").strip()
    if not q:
        ds = ", ".join(f"{d} ({n})" for d, n in disciplines().items())
        return f"disciplines: {ds}\nsearch by topic words (e.g. 'voltage drop', 'beam deflection', 'manning'), " \
               f"a discipline name to list it, or an exact name for full details."
    if q in REGISTRY or q in CARDS:
        return describe(q)
    low = q.lower()
    if low in disciplines():
        rows = [f"{c.name}: {c.summary[:100]}" for c in REGISTRY.values() if c.discipline == low]
        rows += [f"[card] {k.name}: {k.title}" for k in CARDS.values() if k.discipline == low]
        return f"{len(rows)} entries in {low}:\n" + "\n".join(rows)
    words = _tokens(q)
    scored: list[tuple[float, str, str]] = []
    for c in REGISTRY.values():
        hay = {"n": _tokens(c.name), "t": _tokens(" ".join(c.tags)), "ti": _tokens(c.title),
               "s": _tokens(c.summary + " " + c.formula + " " + c.applies), "d": _tokens(c.discipline)}
        sc = sum(3 * hay["n"].count(w) + 2 * hay["t"].count(w) + 2 * hay["ti"].count(w) +
                 hay["s"].count(w) + hay["d"].count(w) for w in words)
        if sc:
            scored.append((sc, c.name, f"{c.name} [{c.discipline}, {c.unit}]: {c.summary[:110]}"))
    for k in CARDS.values():
        hay_n, hay_t = _tokens(k.name + " " + k.title), _tokens(" ".join(k.tags) + " " + k.when)
        sc = sum(3 * hay_n.count(w) + 2 * hay_t.count(w) for w in words)
        if sc:
            scored.append((sc + 0.5, k.name, f"[card] {k.name} [{k.discipline}]: {k.title}"))
    scored.sort(key=lambda x: (-x[0], x[1]))
    if not scored:
        return f"nothing matches {q!r}. Disciplines: {', '.join(disciplines())}. Try fewer or different words."
    shown = scored[:limit]
    head = f"{len(scored)} matches, showing {len(shown)} (engine_search with an exact name gives full details):"
    out = head + "\n" + "\n".join(s for _, _, s in shown)
    worked = [x for x in (_examples(n, 1) for _, n, _ in shown if n in REGISTRY) if x][:MAX_SEARCH_EXAMPLES]
    if worked:      # the inputs and units that work, so the call is right the first time
        out += "\n\nworked examples for the best matches:\n" + "\n".join(worked)
    return out
