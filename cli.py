"""Entry point: python -m ple_harness run|init-config

Pipeline (see PLE_HARNESS_PLAN.md section 3):
  task files -> Tester (checklist + verifiers) -> Planner -> controller loop (Writer / checks / Auditor)
Checklist and plan are cached under <workdir>/.ple so a crashed run resumes without paying for them again.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .assumptions import AssumptionStore
from .auditor import LLMAuditor
from .checks import Registry
from .config import Config
from .controller import Controller
from .llm import LLMClient, LLMError
from .params import ParamStore
from .tester import extract_checklist, make_plan, register_checklist
from .tools import STATE_DIR, Toolbox
from .instructions import WRITER_SYSTEM
from .writer import LLMWriter

TEXT_SUFFIXES = {".md", ".txt", ".rst", ".json", ".yaml", ".yml", ".csv", ".tsv", ".html", ".xml"}
SPEC_CHARS = 150_000


def read_task(task_dir: Path) -> str:
    """Inline readable task files into one spec string; list the rest by name."""
    inlined, others, used = [], [], 0
    for p in sorted(task_dir.rglob("*")):
        if not p.is_file() or any(part.startswith(".") for part in p.relative_to(task_dir).parts):
            continue
        rel = p.relative_to(task_dir)
        if p.suffix.lower() in TEXT_SUFFIXES:
            try:
                text = p.read_text()
            except UnicodeDecodeError:
                others.append(f"{rel} ({p.stat().st_size} bytes)")
                continue
            room = max(SPEC_CHARS - used, 0)
            if len(text) > room:
                text = text[:room] + "\n... [truncated]"
            used += len(text)
            inlined.append(f"=== {rel} ===\n{text}")
        else:
            others.append(f"{rel} ({p.stat().st_size} bytes)")
    tail = ("\n\nOther task files (not inlined, available under ./task/):\n" + "\n".join(f"- {o}" for o in others)
            if others else "")
    return "\n\n".join(inlined) + tail


def run_task(cfg: Config, task_dir: str | Path, workdir: str | Path, client: LLMClient | None = None,
             phase: str = "design", plan: bool = True, audit: bool = True) -> dict:
    task_dir, workdir = Path(task_dir).resolve(), Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    state = workdir / STATE_DIR
    state.mkdir(exist_ok=True)
    client = client or LLMClient.from_config(cfg)
    if (workdir / "task").resolve() != task_dir:
        shutil.copytree(task_dir, workdir / "task", dirs_exist_ok=True)

    spec = read_task(task_dir)
    spent_tokens, spent_cost = 0, 0.0

    # Tester: checklist from the spec only (cached)
    ck_path = state / "checklist.json"
    if ck_path.exists():
        checklist = json.loads(ck_path.read_text())
    else:
        checklist, t, c = extract_checklist(client, spec, cfg.required_files, cfg.effort_for("extract"))
        spent_tokens, spent_cost = spent_tokens + t, spent_cost + c
        ck_path.write_text(json.dumps(checklist, indent=2))

    # Planner (cached)
    plan_text = ""
    if plan:
        pl_path = state / "plan.md"
        if pl_path.exists():
            plan_text = pl_path.read_text()
        else:
            plan_text, t, c = make_plan(client, spec, checklist, cfg.effort_for("plan"))
            spent_tokens, spent_cost = spent_tokens + t, spent_cost + c
            pl_path.write_text(plan_text)

    params = ParamStore(workdir / "params.json")
    registry = Registry()
    register_checklist(registry, checklist, state, params.path, cfg.verifier_timeout)

    brief = "\n".join(f"- {c['id']} ({'hard' if c['hard'] else 'soft'}): {c['text']}" for c in checklist)
    prefix = (WRITER_SYSTEM + f"\n\nSPECIFICATION AND STANDARDS\n\n{spec}\n\nCONSTRAINT CHECKLIST "
              f"(checked automatically after each step)\n{brief}"
              + (f"\n\nPLAN\n{plan_text}" if plan_text else ""))   # stable prefix: never edited afterwards

    writer = LLMWriter(client, Toolbox(workdir, params, cfg.bash_timeout), cfg, prefix)
    auditor = LLMAuditor(client, workdir, spec, cfg.deliverables or cfg.required_files, cfg) if audit else None
    ctrl = Controller(workdir, cfg, params, registry, writer, auditor=auditor,
                      assumptions=AssumptionStore(state / "assumptions.json"))
    ctrl.budget.add(spent_tokens, spent_cost)
    return ctrl.run(phase)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ple_harness")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ic = sub.add_parser("init-config", help="write a starter config.json")
    ic.add_argument("--out", default="config.json")
    ic.add_argument("--provider", default="anthropic", choices=["openai", "anthropic", "gemini"])
    ic.add_argument("--model", default="unset")
    r = sub.add_parser("run", help="run the harness on one task")
    r.add_argument("--task-dir", required=True)
    r.add_argument("--workdir", required=True)
    r.add_argument("--config", required=True)
    r.add_argument("--phase", default="design")
    r.add_argument("--no-plan", action="store_true")
    r.add_argument("--no-audit", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd == "init-config":
        Config(provider=a.provider, model=a.model, max_tokens=20_000_000,
               required_files=["REPLACE_ME.txt"]).save(a.out)
        print(f"wrote {a.out}: set model, required_files and prices (price_in_per_m / price_out_per_m)")
        return 0

    cfg = Config.load(a.config)
    if cfg.model == "unset":
        print("config: set \"model\"", file=sys.stderr)
        return 1
    if not cfg.required_files:
        print("warning: required_files is empty, so the manifest check cannot tell when files are missing",
              file=sys.stderr)
    if cfg.price_in_per_m == 0 and cfg.price_out_per_m == 0:
        print("warning: prices are 0, so max_cost_usd will never stop the run", file=sys.stderr)
    try:
        rep = run_task(cfg, a.task_dir, a.workdir, phase=a.phase, plan=not a.no_plan, audit=not a.no_audit)
    except LLMError as e:
        print(f"model access failed: {e}", file=sys.stderr)
        return 3
    print(json.dumps(rep, indent=2))
    return 0 if rep["stop_reason"] == "clean" else 2


if __name__ == "__main__":
    raise SystemExit(main())
