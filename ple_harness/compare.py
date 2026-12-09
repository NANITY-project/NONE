"""Compare the engine division's tables with the RAW division's: inputs first, then results.

Code does this, not a model. It reports differences and never picks a winner.

Pairing rows (who judges "similar"?): code first, in three passes, cheapest and most consistent first.
  1. the same normalised quantity name
  2. the same source file and location (inputs only: two names for the same cell of the same file)
  3. the best unique word overlap (Jaccard) at or above NAME_SIMILARITY
Rows still unpaired are listed as `unmatched`; only those are left for RAW to judge in the repair step.

Values: RAW's value is converted into the engine's unit (pint, with the engines' fallback table) and the two
agree when they differ by at most `rtol` relative. Tolerances are stated in the report.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from .engines import call as engine_call
from .tables import Row, norm_name

NAME_SIMILARITY = 0.6
RTOL_INPUTS = float(os.environ.get("PLE_RTOL_INPUTS", "0.001"))     # inputs are read from files: they should be equal
RTOL_RESULTS = float(os.environ.get("PLE_RTOL_RESULTS", "0.02"))    # results may differ by method and rounding
ATOL = 1e-12
NO_UNIT = {"", "-", "none", "dimensionless", "ratio", "1"}


@dataclass
class Diff:
    table: str            # "input" | "result"
    kind: str             # value | units | type
    quantity: str
    engine: Any
    raw: Any
    detail: str = ""

    def line(self) -> str:
        return f"[{self.table}] {self.quantity}: engine {self.engine} vs RAW {self.raw}. {self.detail}".strip()


@dataclass
class Comparison:
    rtol_inputs: float = RTOL_INPUTS
    rtol_results: float = RTOL_RESULTS
    matched: int = 0
    pairs: list[tuple[str, Row, Row]] = field(default_factory=list)      # (table, engine row, RAW row), diffs or not
    diffs: list[Diff] = field(default_factory=list)                     # inputs first, then results
    only_engine: list[tuple[str, Row]] = field(default_factory=list)     # (table, row)
    only_raw: list[tuple[str, Row]] = field(default_factory=list)

    @property
    def unmatched_results(self) -> int:
        return sum(t == "result" for t, _ in self.only_engine + self.only_raw)

    @property
    def agree(self) -> bool:
        """No disagreement found: every paired row agrees and no result is on one side only."""
        return not self.diffs and self.unmatched_results == 0

    def items(self) -> list[dict]:
        """Everything that needs a verdict, numbered from 1 in a fixed order: value differences, then rows on one side only.
        {id, quantity, text}. The repair must answer every id; `render(numbered=True)` prints the same ids."""
        out = [{"id": 0, "quantity": d.quantity, "text": d.line()} for d in self.diffs]
        for side, rows in (("engine only", self.only_engine), ("RAW only", self.only_raw)):
            for table, r in rows:
                out.append({"id": 0, "quantity": r.quantity,
                            "text": f"[{table}] {side}: {r.quantity} = {r.value} {r.unit}".rstrip()})
        for n, it in enumerate(out, 1):
            it["id"] = n
        return out

    def render(self, numbered: bool = False) -> str:
        head = (f"Compared by code. Tolerance: inputs {self.rtol_inputs:g} relative, results "
                f"{self.rtol_results:g} relative, after unit conversion. {self.matched} rows paired.")
        lines = [head]
        if numbered:
            lines += [f"#{it['id']} {it['text']}" for it in self.items()]
        else:
            lines += [d.line() for d in self.diffs]
            for side, rows in (("engine only", self.only_engine), ("RAW only", self.only_raw)):
                for table, r in rows:
                    lines.append(f"[{table}] {side}: {r.quantity} = {r.value} {r.unit}".rstrip())
        if len(lines) == 1:
            lines.append("No differences found.")
        return "\n".join(lines)


# ------------------------------------------------------------------ values
def _unit(u: str) -> str:
    s = str(u or "").strip().replace("²", "^2").replace("³", "^3").replace("·", "*")
    return "" if s.lower() in NO_UNIT else s


def convert(value: float, from_unit: str, to_unit: str) -> float | None:
    """value in from_unit expressed in to_unit; None when the engines cannot convert between them."""
    f, t = _unit(from_unit), _unit(to_unit)
    if f == t:
        return value
    if not f or not t:
        return None
    res = engine_call("unit_convert", {"value": value, "from_unit": f, "to_unit": t})
    v = res.get("value")
    return float(v) if "error" not in res and isinstance(v, (int, float)) else None


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def close(a: float, b: float, rtol: float) -> bool:
    return abs(a - b) <= max(ATOL, rtol * max(abs(a), abs(b)))


def compare_values(table: str, e: Row, r: Row, rtol: float) -> Diff | None:
    ev, rv = e.value, r.value
    if _number(ev) and _number(rv):
        conv = convert(rv, r.unit, e.unit)
        if conv is None:
            return Diff(table, "units", e.quantity, f"{ev} {e.unit}".strip(), f"{rv} {r.unit}".strip(),
                        "units cannot be converted into each other: someone has a unit slip or a different quantity")
        if close(float(ev), conv, rtol):
            return None
        rel = abs(float(ev) - conv) / max(abs(float(ev)), abs(conv), ATOL)
        return Diff(table, "value", e.quantity, f"{ev:.6g} {e.unit}".strip(),
                    f"{rv:.6g} {r.unit}".strip(), f"after conversion RAW = {conv:.6g} {e.unit}; relative gap {rel:.3g}".strip())
    if _number(ev) != _number(rv):
        return Diff(table, "type", e.quantity, ev, rv, "one side is a number and the other is text")
    if norm_name(ev) != norm_name(rv):
        return Diff(table, "value", e.quantity, ev, rv, "text values differ")
    return None


# ------------------------------------------------------------------ pairing
def _similarity(a: str, b: str) -> float:
    x, y = set(norm_name(a).split()), set(norm_name(b).split())
    return len(x & y) / len(x | y) if x | y else 0.0


def _where(r: Row) -> tuple[str, str]:
    return (os.path.basename(r.source_file).lower(), norm_name(r.location))


def pair_rows(engine: list[Row], raw: list[Row], by_location: bool) -> tuple[list[tuple[Row, Row]], list[Row], list[Row]]:
    left, right = list(engine), list(raw)
    pairs: list[tuple[Row, Row]] = []

    def take(match) -> None:
        for e in list(left):
            for r in right:
                if match(e, r):
                    pairs.append((e, r))
                    left.remove(e)
                    right.remove(r)
                    break

    take(lambda e, r: norm_name(e.quantity) == norm_name(r.quantity))
    if by_location:
        take(lambda e, r: all(_where(e)) and _where(e) == _where(r))
    scored = sorted(((_similarity(e.quantity, r.quantity), i, j) for i, e in enumerate(left) for j, r in enumerate(right)),
                    key=lambda t: -t[0])
    used_l, used_r = set(), set()
    for s, i, j in scored:
        if s < NAME_SIMILARITY:
            break
        if i in used_l or j in used_r:
            continue
        used_l.add(i)
        used_r.add(j)
        pairs.append((left[i], right[j]))
    return (pairs, [e for i, e in enumerate(left) if i not in used_l],
            [r for j, r in enumerate(right) if j not in used_r])


def compare_tables(engine_inputs: list[Row], engine_results: list[Row], raw_inputs: list[Row],
                   raw_results: list[Row], rtol_inputs: float = RTOL_INPUTS,
                   rtol_results: float = RTOL_RESULTS) -> Comparison:
    cmp = Comparison(rtol_inputs=rtol_inputs, rtol_results=rtol_results)
    for table, e_rows, r_rows, rtol in (("input", engine_inputs, raw_inputs, rtol_inputs),
                                         ("result", engine_results, raw_results, rtol_results)):
        pairs, only_e, only_r = pair_rows(e_rows, r_rows, by_location=(table == "input"))
        cmp.matched += len(pairs)
        cmp.pairs += [(table, e, r) for e, r in pairs]
        for e, r in pairs:
            d = compare_values(table, e, r, rtol)
            if d:
                cmp.diffs.append(d)
        cmp.only_engine += [(table, e) for e in only_e]
        cmp.only_raw += [(table, r) for r in only_r]
    return cmp
