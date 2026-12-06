"""Controller: owns loop state, retries, budget, stuck detection, ledger, regression guard.

The model never decides it is done. The pain meter, the manifest and (optionally) the Auditor do.
Model-agnostic: plug a Writer in; everything else is deterministic.
"""
from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .checks import CheckContext, CheckResult, Registry
from .config import Config
from .generators import GeneratorRegistry
from .assumptions import AssumptionStore
from .ledger import Budget, Ledger, StuckDetector
from .painmeter import PainReport, measure, regressions
from .params import ParamStore


# ------------------------------------------------------------------ interfaces
@dataclass
class StepInput:
    iteration: int
    phase: str
    effort: str
    inbox: list[str]
    ledger: str


@dataclass
class StepOutput:
    tokens: int = 0
    cost: float = 0.0
    tool_sig: str = ""        # signature of the main tool call, for stuck detection
    claims_done: bool = False  # advisory only; never ends the run
    notes: str = ""            # "tried X" in the writer's own words, goes into the ledger


class Writer(Protocol):
    def step(self, inp: StepInput) -> StepOutput: ...


@dataclass
class AuditOutcome:
    passed: bool
    issues: list[str] = field(default_factory=list)
    tokens: int = 0
    cost: float = 0.0


class Auditor(Protocol):
    def audit(self, items: list[CheckResult]) -> AuditOutcome: ...


# -------------------------------------------------------------------- manifest
def check_manifest(workdir: Path, required: list[str]) -> CheckResult:
    missing = [f for f in required if not (workdir / f).exists() or (workdir / f).stat().st_size == 0]
    return CheckResult(passed=not missing, detail=f"missing or empty: {missing}" if missing else "ok")


# ------------------------------------------------------------------ controller
class Controller:
    def __init__(self, workdir: str | Path, cfg: Config, params: ParamStore, registry: Registry,
                 writer: Writer, generators: GeneratorRegistry | None = None,
                 auditor: Auditor | None = None, assumptions: AssumptionStore | None = None):
        self.workdir = Path(workdir)
        self.state = self.workdir / ".ple"
        self.state.mkdir(parents=True, exist_ok=True)
        self.cfg, self.params, self.registry = cfg, params, registry
        self.writer, self.generators, self.auditor = writer, generators, auditor
        self.assumptions = assumptions
        self.ctx = CheckContext(self.workdir, params)
        self.ledger = Ledger(self.state / "ledger.txt")
        self.budget = Budget(cfg.max_tokens, cfg.max_cost_usd, cfg.max_seconds, cfg.max_retries)
        self.stuck = StuckDetector(cfg.stuck_window)
        self.deliverables = cfg.deliverables or cfg.required_files
        self.inbox: list[str] = []
        self.prev: list[CheckResult] = []
        self.best: tuple[float, int] | None = None   # (pain score, unverified count)
        self.stuck_events = 0
        self.iteration = 0
        self.stop_reason = ""

    # ------------------------------------------------------------- utilities
    def log(self, event: str, **data) -> None:
        with (self.state / "events.jsonl").open("a") as f:
            f.write(json.dumps({"t": round(time.time(), 2), "i": self.iteration, "event": event, **data}) + "\n")

    def snapshot(self, tag: str) -> None:
        dst = self.state / "snap" / tag
        if dst.exists():
            shutil.rmtree(dst)
        for rel in self.deliverables:
            src = self.workdir / rel
            if src.exists():
                (dst / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst / rel)
        (dst / "params.json").parent.mkdir(parents=True, exist_ok=True)
        (dst / "params.json").write_text(json.dumps(self.params.all(), indent=2))

    def restore(self, tag: str) -> None:
        src = self.state / "snap" / tag
        if not src.exists():
            return
        for rel in self.deliverables:
            if (src / rel).exists():
                (self.workdir / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src / rel, self.workdir / rel)

    def evaluate(self) -> tuple[list[CheckResult], PainReport]:
        """Full-suite run every time: this is the regression guard."""
        results = self.registry.run(self.ctx)
        results.append(self._named(check_manifest(self.workdir, self.cfg.required_files), "manifest"))
        if self.assumptions:
            self.assumptions.refresh(results, self.workdir, self.params)
        return results, measure(results)

    @staticmethod
    def _named(r: CheckResult, name: str) -> CheckResult:
        r.name = name
        return r

    # -------------------------------------------------------------- main loop
    def run(self, phase: str = "design") -> dict:
        try:
            while True:
                reason = self._tick(phase)
                if reason:
                    self.stop_reason = reason
                    break
        finally:
            self.finalize()
        return self.report()

    def _tick(self, phase: str) -> str:
        over = self.budget.exceeded()
        if over:
            return over
        self.iteration += 1
        before = self.params.all()
        out = self.writer.step(StepInput(self.iteration, phase, self.cfg.effort_for(phase),
                                         self.inbox, self.ledger.render()))
        self.inbox = []
        self.budget.add(out.tokens, out.cost)

        # assumption dependency graph: changed params regenerate dependent files
        changed = _diff_params(before, self.params.all())
        if changed and self.generators:
            regen = self.generators.dependents(changed)
            if regen:
                errs = self.generators.run(self.ctx, regen)
                self.log("regenerated", generators=regen, errors=errs)
                for n, e in errs.items():
                    self.inbox.append(f"Generator {n} crashed after param change: {e}")

        results, pain = self.evaluate()
        self.log("pain", score=pain.score, hard=[r.name for r in pain.hard_fail],
                 soft=[r.name for r in pain.soft_fail], thin=[r.name for r in pain.thin],
                 unverified=[r.name for r in pain.unverified], tokens=self.budget.tokens, cost=round(self.budget.cost, 4))

        for name in regressions(self.prev, results):
            self.inbox.append(f"REGRESSION: {name} passed before your last change and fails now.")
            self.ledger.add(f"{out.notes or 'last change'} -> broke {name}")
        self.prev = results

        # always-have-a-submission: keep the best state seen so far
        key = (pain.score, len(pain.unverified))
        if self.best is None or key < self.best:
            self.best = key
            self.snapshot("best")
            self.log("snapshot_best", score=pain.score)

        capped_all = True
        for r in pain.hard_fail + pain.soft_fail:
            self.budget.note_failure(r.name)
            if r.hard and not self.budget.capped(r.name):
                capped_all = False
            self.ledger.add(f"{(out.notes or 'attempt')[:120]} -> {r.name} failing: {r.detail[:160]}")
            self.inbox.append(f"FAIL {r.name}: {r.detail}")
        for r in pain.thin:
            self.inbox.append(f"THIN MARGIN {r.name}: {r.detail}")

        if self.stuck.record(out.tool_sig, pain.score):
            self.stuck_events += 1
            self.inbox.append("STUCK: same action or no progress. Re-read the ledger and plan, change approach.")
            self.log("stuck", n=self.stuck_events)
            if self.stuck_events >= self.cfg.max_stuck_events:
                return "stuck"

        if pain.clean:
            verdict = self._audit(pain)
            if verdict is None:
                return "clean"
            self.inbox.extend(verdict)
        elif out.claims_done:
            self.inbox.append("You said done, but hard checks fail. Fix them first.")
        elif capped_all and pain.hard_fail:
            return "retry_cap"
        return ""

    def _audit(self, pain: PainReport) -> list[str] | None:
        """None = accept. Otherwise a list of issues to send back to the Writer."""
        if not pain.unverified or self.auditor is None:
            return None
        res = self.auditor.audit(pain.unverified)
        self.budget.add(res.tokens, res.cost)
        self.log("audit", passed=res.passed, issues=res.issues)
        if res.passed:
            return None
        for i in res.issues:
            self.ledger.add(f"auditor: {i[:160]}")
        return [f"AUDIT: {i}" for i in res.issues]

    # --------------------------------------------------------------- finalize
    def finalize(self) -> None:
        """Runs even on crash/timeout: leave the best gradable state in place."""
        try:
            results, pain = self.evaluate()
            key = (pain.score, len(pain.unverified))
            if self.best is not None and key > self.best:
                self.restore("best")
                self.log("restored_best", from_score=pain.score, to_score=self.best[0])
        except Exception as e:
            self.log("finalize_error", error=repr(e))

    def report(self) -> dict:
        results, pain = self.evaluate()
        rep = {
            "stop_reason": self.stop_reason,
            "iterations": self.iteration,
            "pain_score": pain.score,
            "hard_fail": [r.name for r in pain.hard_fail],
            "soft_fail": [r.name for r in pain.soft_fail],
            "thin_margin": [r.name for r in pain.thin],
            "unverified": [r.name for r in pain.unverified],
            "tokens": self.budget.tokens,
            "cost_usd": round(self.budget.cost, 4),
        }
        (self.state / "report.json").write_text(json.dumps(rep, indent=2))
        return rep


def _diff_params(a: dict, b: dict, prefix: str = "") -> set[str]:
    out: set[str] = set()
    for k in set(a) | set(b):
        name = f"{prefix}{k}"
        va, vb = a.get(k), b.get(k)
        if isinstance(va, dict) and isinstance(vb, dict):
            out |= _diff_params(va, vb, name + ".")
        elif va != vb:
            out.add(name)
    return out
