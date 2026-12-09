"""Grading of one division's output: the critic's findings and the verifier results. No answer key, no winner.

The grader shows which checks each side passed and by what margin. It cannot say which answer is true: the
checklist and the verifiers were written by the same model as both answers.

A verifier is a Python script from the checklist. It reads
  $PLE_RESULTS   the division's results table, {quantity: {"value", "unit"}}, the numbers under test
  $PLE_ROOT      the folder holding that division's deliverable files (empty for the engine division, which
                 writes none: a verifier that needs a file then reports itself unverified)
and prints one JSON line {"passed", "margin", "detail"}.
"""
from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .checks import CheckResult
from .compare import Comparison
from .critic import Critic, Issue, cited_value_issues
from .engines import REGISTRY
from .tables import Row, norm_name, results_json
from .tester import normalise_checklist, parse_json_block, run_verifier


@dataclass
class VerifierOutcome:
    id: str
    text: str
    hard: bool
    verified: bool            # False: no script, or the script crashed or timed out
    passed: bool
    margin: float | None = None
    detail: str = ""
    quantities: list[str] = field(default_factory=list)

    def line(self) -> str:
        if not self.verified:
            return f"{self.id}: not verified ({self.detail[:140]})"
        m = f", margin {self.margin:+.3g}" if self.margin is not None else ""
        return f"{self.id} ({'hard' if self.hard else 'soft'}): {'PASS' if self.passed else 'FAIL'}{m}. {self.detail[:140]}"


@dataclass
class SideGrade:
    side: str                                  # "engine" | "raw"
    issues: list[Issue] = field(default_factory=list)
    verifiers: list[VerifierOutcome] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)      # results with no calculator or passing verifier behind them
    assertions: list[str] = field(default_factory=list)       # results whose "basis" only asserts, with no formula or source

    def failed_hard(self) -> list[VerifierOutcome]:
        return [v for v in self.verifiers if v.verified and v.hard and not v.passed]

    def blocking(self) -> list[str]:
        """What must be fixed on this side: blocking critic findings and failed hard verifiers."""
        return ([i.line() for i in Critic.blocking(self.issues)]
                + [f"check {v.id} failed: {v.detail[:160]}" for v in self.failed_hard()])

    def render(self) -> str:
        label = {"engine": "ENGINE division (no files, its numbers only)", "raw": "RAW division (files and numbers)"}[self.side]
        lines = [f"{label}:"]
        shown = Critic.blocking(self.issues)
        lines += [f"  finding: {i.line()}" for i in shown[:10]] or ["  no blocking findings"]
        lines += [f"  check {v.line()}" for v in self.verifiers] or ["  (no checks)"]
        if self.assertions:
            lines.append("  results whose basis only asserts, with no formula, calculator or source (compute them or say they are "
                         "unchecked): " + "; ".join(self.assertions[:10]))
        if self.unsupported:
            lines.append(f"  results with no calculator or passing verifier behind them ({len(self.unsupported)}), treat as "
                         "unchecked: " + ", ".join(self.unsupported[:15]) + (" ..." if len(self.unsupported) > 15 else ""))
        return "\n".join(lines)


# ------------------------------------------------------------------ checklist
def parse_checklist(text: str) -> list[dict]:
    """Checklist items from the engine division's reply. Keeps `quantities`, the names of the numbers an item verifies."""
    data = parse_json_block(text)
    items = normalise_checklist(data)
    raw = data.get("items") if isinstance(data, dict) else data
    by_id: dict[str, list[str]] = {}
    for n, it in enumerate(raw if isinstance(raw, list) else [], 1):
        if isinstance(it, dict) and isinstance(it.get("quantities"), list):
            cid = re.sub(r"[^A-Za-z0-9_]", "", str(it.get("id") or f"C{n}")) or f"C{n}"
            by_id[cid] = [str(q) for q in it["quantities"]]
    for it in items:
        it["quantities"] = by_id.get(it["id"], [])
    return items


def write_verifiers(items: list[dict], state: Path) -> dict[str, Path | None]:
    vdir = state / "verifiers"
    vdir.mkdir(parents=True, exist_ok=True)
    scripts: dict[str, Path | None] = {}
    for it in items:
        scripts[it["id"]] = None
        if it.get("verifier"):
            scripts[it["id"]] = vdir / f"{it['id']}.py"
            scripts[it["id"]].write_text(it["verifier"])
    return scripts


def run_verifiers(items: list[dict], scripts: dict[str, Path | None], side: str, results: list[Row], root: Path,
                  state: Path, timeout: int) -> list[VerifierOutcome]:
    rpath = state / f"results_{side}.json"
    rpath.write_text(json.dumps(results_json(results), indent=2))
    params = state / "params.json"
    if not params.exists():
        params.write_text("{}")
    out = []
    for it in items:
        script = scripts.get(it["id"])
        if script is None:
            res = CheckResult(passed=True, verified=False, detail=f"no script: {it['text']}")
        else:
            res = run_verifier(script, root, params, timeout, results_path=rpath)
        out.append(VerifierOutcome(it["id"], it["text"], it["hard"], res.verified, res.passed, res.margin,
                                   res.detail, it.get("quantities", [])))
    return out


# ------------------------------------------------------------------ one side
def grade_side(side: str, *, items: list[dict], scripts: dict[str, Path | None], inputs: list[Row],
               results: list[Row], root: Path, state: Path, timeout: int,
               read_source: Callable[[str], bytes] | None = None, critic: Critic | None = None) -> SideGrade:
    g = SideGrade(side)
    if read_source is not None:
        g.issues += cited_value_issues(inputs, read_source)
    if critic is not None:
        g.issues += critic.review()
    g.verifiers = run_verifiers(items, scripts, side, results, root, state, timeout)
    return g


def empty_root() -> Path:
    """A folder with nothing in it: the 'deliverables' of the engine division."""
    return Path(tempfile.mkdtemp(prefix="ple-engine-root-"))


# ------------------------------------------------------------------ which delivered numbers are checked
def _engine_calculated(basis: str) -> bool:
    return any(tok in REGISTRY for tok in re.findall(r"[A-Za-z0-9_]+", basis))


def unverified_quantities(raw_results: list[Row], engine_results: list[Row], cmp: Comparison | None,
                          raw_grade: SideGrade | None) -> list[str]:
    """Numbers with no calculator and no verifier behind them.

    A delivered number is verified when the engine division computed the same quantity with a calculator and the
    two agree, or when a passing verifier lists it. Everything else is reported as unverified."""
    agreed: set[str] = set()
    if cmp is not None:
        bad = {d.quantity for d in cmp.diffs}
        agreed = {norm_name(r.quantity) for t, e, r in cmp.pairs
                  if t == "result" and e.quantity not in bad and _engine_calculated(e.basis)}
    covered = {norm_name(q) for v in (raw_grade.verifiers if raw_grade else []) if v.verified and v.passed
               for q in v.quantities}
    return [r.quantity for r in raw_results if norm_name(r.quantity) not in agreed | covered]


# ------------------------------------------------------------------ the grade says which results nothing backs
SUPPORTED_BASIS = re.compile(r"[0-9=*/+^]|\b(?:sqrt|sum|min|max|read from|taken from|from the|table|clause|section|eq(?:uation)?\.?|per|"
                             r"python|script|numpy|scipy|computed|calculated|summed|counted)\b", re.I)


def mark_unsupported(grade: SideGrade, raw_results: list[Row], engine_results: list[Row], cmp: Comparison | None) -> SideGrade:
    """Put the unverified results inside the grade (B11), where the repair and the final message both read them.
    `assertions`: a result whose basis states a conclusion without a formula, calculator or source ("all rows cite valid
    documents"): nothing was computed. `unsupported`: no calculator-backed agreement and no passing verifier."""
    grade.unsupported = unverified_quantities(raw_results, engine_results, cmp, grade)
    grade.assertions = [f"{r.quantity} = {r.value} (basis: {str(r.basis).strip()[:80] or 'none'})" for r in raw_results
                        if not SUPPORTED_BASIS.search(str(r.basis or "")) and not _engine_calculated(str(r.basis or ""))]
    return grade
