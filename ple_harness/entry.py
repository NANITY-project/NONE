"""Pipeline for a run inside the PLE evaluation (one task per process, files in a separate container).

One model, no writer/auditor/tester roles, deterministic code for checking. Each division and each step starts
with an empty history and sees the original task, the brief, its own step and the values saved so far.

  Plan              task + input files (read only)   ->  brief, steps, deliverable paths
  Engine division   engines + worked examples        ->  input table, results, checklist, verifiers      (runs first)
  RAW division      model alone + failure databases  ->  deliverables + its own input table              (blind to the engine)
  Compare + grade   code only                        ->  differences, critic findings, verifier results for BOTH
  Repair            RAW sees the engine's answer and the grading, and fixes its deliverables once

PLE_MODE selects what runs, for the ablation in the design: `alone` (RAW on the whole task, no plan), `plan`
(plan + RAW steps) or `full` (the default). Nothing here names a task, a discipline or a file.
"""
from __future__ import annotations

import json
import os
import random
import re
import shlex
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .compare import Comparison, compare_tables
from .config import Config
from .critic import Critic, excerpt_around
from .division import (DivisionResult, Repair, Tally, budgeted, complete_decisions, repair_message, run_checklist,
                       run_division, run_repair)
from .failures import render as render_failures
from .failures import retrieve
from .grade import SideGrade, empty_root, grade_side, mark_unsupported, unverified_quantities, write_verifiers
from .instructions import ENGINE_STEP_SYSTEM, RAW_STEP_SYSTEM, _ENGINES_ON
from .llm import LLMClient, LLMError
from .plan import Plan, run_planner, single_step_plan
from .remote import Mirror, Remote, RemoteToolbox
from .writer import STOP_MARGIN_SEC

WRAP_UP_MARGIN_SEC = 600     # keep this much of the task's time for the final pull and the done message
PLAN_ATTEMPTS = int(os.environ.get("PLE_PLAN_ATTEMPTS", "2"))
PLAN_BACKOFF = (45, 120)     # seconds before attempt 2 and 3 (the LLM layer already waits out short 503 bursts)
# Share of the time that remains when each phase starts; whatever a phase leaves unused goes to the next one.
PLAN_SHARE, ENGINE_SHARE, RAW_SHARE = 0.10, 0.30, 0.65      # compare and repair get the rest
MODES = ("alone", "plan", "full")
OUTPUT_FILE = re.compile(r"[\w][\w\-./]*\.(?:xlsx|xlsm|csv|json|md|txt|pdf|dxf|docx|pptx|zip|py|png|svg|stl|ifc|dwg)\b", re.I)


def pipeline_mode(log=lambda m: None) -> str:
    mode = os.environ.get("PLE_MODE", "full").strip().lower() or "full"
    if mode not in MODES:
        log(f"PLE_MODE={mode!r} is not one of {MODES}: using 'full'")
        return "full"
    return mode


def split_deliverables(remote: Remote, paths: list[str]) -> tuple[list[str], list[str]]:
    """(files, directories). Some tasks deliver a whole folder (a trailing '/', or a folder that already
    exists). Folders are never mirrored or required by the local manifest check: they stay in the task
    container, where they are graded, and are only named in the final message."""
    dirs = {p for p in paths if p.endswith("/")}
    rest = [p for p in paths if p not in dirs]
    if rest:
        cmd = "for p in " + " ".join(shlex.quote(p) for p in rest) + '; do [ -d "$p" ] && printf "%s\\n" "$p"; done; true'
        try:
            dirs |= {line for line in remote.exec(cmd, 30)[1].splitlines() if line in rest}
        except remote.fatal:
            raise
        except Exception:
            pass
    return [p for p in paths if p not in dirs], [p for p in paths if p in dirs]


def _make_trace(remote):
    """DEBUG_TRACE=1: show every model turn and tool result as it happens (container stderr and the evaluator log)."""
    def trace(text: str) -> None:
        print(text, file=sys.stderr, flush=True)
        remote.log(text)
    return trace


def fallback_deliverables(remote: Remote, instruction: str) -> list[str]:
    """Used when there is no plan: file names the task text asks for that do not exist yet
    (inputs already exist, outputs do not). Gives the checks something to guard."""
    names = list(dict.fromkeys(m.group(0) for m in OUTPUT_FILE.finditer(instruction)))
    if not names:
        return []
    cmd = "for p in " + " ".join(shlex.quote(remote.abspath(n)) for n in names) + '; do [ -e "$p" ] || printf "%s\\n" "$p"; done; true'
    try:
        return [l for l in remote.exec(cmd, 30)[1].splitlines() if l.strip()]
    except remote.fatal:
        raise
    except Exception:
        return []


def plan_with_retries(client: LLMClient, tools, instruction: str, effort: str, *, tally: Tally, log=lambda m: None,
                      time_left=lambda: None, trace=None, attempts: int | None = None, backoff: tuple | None = None,
                      sleep=None) -> Plan | None:
    """The plan, or None when every attempt failed. Unusable output and an unavailable endpoint are both retried after a pause."""
    attempts = PLAN_ATTEMPTS if attempts is None else attempts
    backoff = PLAN_BACKOFF if backoff is None else backoff
    sleep = sleep or time.sleep
    for n in range(1, attempts + 1):
        try:
            return run_planner(client, tools, instruction, effort, tally=tally, time_left=time_left, trace=trace)
        except (LLMError, ValueError) as e:
            log(f"Plan attempt {n}/{attempts} failed: {e}"[:500])
            if n == attempts:
                break
            wait = backoff[min(n - 1, len(backoff) - 1)] * random.uniform(0.8, 1.2)
            left = time_left()
            if left is not None and left < wait + 900:
                break               # not enough task time left to wait and still do the work
            sleep(wait)
    return None


def list_input_names(remote: Remote, limit: int = 400) -> set[str]:
    """Lower-case names of the files that already exist in the task container's working folder: inputs, never deliverables.
    Best effort; an empty set only makes the critic's naming check a little less informed."""
    try:
        _, out, _ = remote.exec(f"find {shlex.quote(remote.workdir)} -maxdepth 3 -type f 2>/dev/null | head -{int(limit)}", 30)
    except remote.fatal:
        raise
    except Exception:
        return set()
    return {Path(line.strip()).name.lower() for line in out.splitlines() if line.strip()}


PROBE_MODULES = ("numpy", "scipy", "pandas", "openpyxl", "xlsxwriter", "ezdxf", "reportlab", "pdfplumber", "pypdf", "PyPDF2", "fitz",
                 "matplotlib", "shapely", "sympy", "docx", "pptx", "ifcopenshell", "trimesh", "plyfile", "open3d", "lxml", "yaml",
                 "PIL", "cv2", "networkx", "sklearn")


def probe_modules(remote: Remote, names=PROBE_MODULES) -> str:
    """One line for the environment note: which common Python modules the task container has and which it lacks, so the
    model stops importing what is not there (pandas, pypdf, ifcopenshell ...). Task-agnostic; '' when it cannot be probed."""
    code = ("import importlib.util as u; n=%r; "
            "print('HAVE ' + ' '.join(x for x in n if u.find_spec(x))); print('LACK ' + ' '.join(x for x in n if not u.find_spec(x)))" % (list(names),))
    try:
        rc, out, _ = remote.exec(f"python3 -c {shlex.quote(code)} 2>/dev/null", 30)
    except remote.fatal:
        raise
    except Exception:
        return ""
    have = lack = None
    for line in out.splitlines():
        if line.startswith("HAVE "):
            have = line[5:].split()
        elif line.startswith("LACK "):
            lack = line[5:].split()
    if rc != 0 or have is None or lack is None:
        return ""
    return ("Python modules in this container (checked): installed: " + (", ".join(have) or "none")
            + "; NOT installed: " + (", ".join(lack) or "none")
            + ". Do not import a module from the second list; use one from the first, or the standard library.")


HELPERS_PATH = "/tmp/ple_helpers.py"
HELPERS_NOTE = ("Helper module (already in the container; import it, do not rewrite it): "
                "import sys; sys.path.insert(0, '/tmp'); import ple_helpers as h. "
                "READERS: h.ifc_summary(path) (walls in world coordinates, storeys, doors, unit; no ifcopenshell needed), "
                "h.ply_summary(path) (point-cloud extents and heights), h.dxf_summary(path) (layers, extents, texts), "
                "h.compare_extents(ifc=..., dxf=..., scan=...) (do the sources agree?). "
                "BUILDERS: h.write_xlsx, h.write_dxf, h.write_pdf, h.pack_zip(path, files, exact=[...]). "
                "Measure the real files with the readers; never guess a dimension from raw text.")


ENGINES_DIR = "/tmp/ple_engines"
ENGINES_NOTE = ("Calculators for your own scripts (pure Python, already in the container): "
                "import sys; sys.path.insert(0, '/tmp'); from ple_engines import value, require, output, call, search, describe. "
                "value('three_phase_current', p_w=..., v_ll=..., pf=...) returns the number, require(...)['value'] likewise, "
                "output(name, key, **inputs) a secondary result. Use them in loops (many footings, cables, members) instead of one "
                "tool call each. They hold formulas only, never code tables: read tables from the task.")


def push_engines(remote: Remote) -> str:
    """Copy the calculator package into the task container as /tmp/ple_engines (stdlib only, relative imports), so a script can
    loop over dozens of members. The note for the environment text, or '' if switched off or it could not be copied."""
    if not _ENGINES_ON:
        return ""
    src = Path(__file__).parent / "engines"
    try:
        for f in sorted(src.rglob("*.py")):
            remote.write(f"{ENGINES_DIR}/{f.relative_to(src).as_posix()}", f.read_text(encoding="utf-8"))
    except remote.fatal:
        raise
    except Exception:
        return ""
    return ENGINES_NOTE


def push_helpers(remote: Remote) -> str:
    """Copy ple_helpers.py into the task container; the note for the environment text, or '' if it could not be copied."""
    try:
        remote.write(HELPERS_PATH, (Path(__file__).parent / "ple_helpers.py").read_text(encoding="utf-8"))
    except remote.fatal:
        raise
    except Exception:
        return ""
    return HELPERS_NOTE


def debug_dump(log, title: str, text: str, chunk: int = 15000) -> None:
    """DEBUG_TRACE=1: the comparison, verdicts and mismatches go to the evaluator log (the kit keeps it under agent/serve.log).
    The state folder is a temp dir inside the container and is gone when it stops; the deliverables folder must hold exactly
    the required files, so nothing is written there."""
    if os.environ.get("DEBUG_TRACE") != "1" or not text.strip():
        return
    parts = [text[i:i + chunk] for i in range(0, len(text), chunk)] or [""]
    for n, part in enumerate(parts, 1):
        log(f"[DEBUG {title} {n}/{len(parts)}]\n{part}")


# ------------------------------------------------------------------ input differences: excerpts and the mismatch log
def input_diff_excerpts(cmp: Comparison | None, read, limit: int = 8) -> str:
    """For each input that differs, the text around each side's citation, so deciding who is right is a check of two excerpts."""
    if cmp is None:
        return ""
    blocks = []
    for d in cmp.diffs:
        if d.table != "input" or len(blocks) >= limit:
            continue
        pair = next((p for p in cmp.pairs if p[0] == "input" and d.quantity in (p[1].quantity, p[2].quantity)), None)
        if pair is None:
            continue
        _, e, r = pair
        blocks.append(f"{d.quantity}\n  engine says {e.value} {e.unit} [{e.source_file} @ {e.location}]:\n    {excerpt_around(e, read)}"
                      f"\n  RAW says {r.value} {r.unit} [{r.source_file} @ {r.location}]:\n    {excerpt_around(r, read)}")
    return "\n\n".join(blocks)


def log_input_mismatches(cmp: Comparison | None, state: Path, log=lambda m: None) -> None:
    """Every input difference or unpaired input goes to state/input_mismatches.jsonl, so repeating patterns can become
    worked examples or calculator checks after a test run."""
    if cmp is None:
        return
    rows = [{"kind": "diff", "quantity": d.quantity, "engine": d.engine, "raw": d.raw, "detail": d.detail}
            for d in cmp.diffs if d.table == "input"]
    rows += [{"kind": f"{side}_only", "quantity": r.quantity, "value": r.value, "unit": r.unit, "source": r.source_file}
             for side, group in (("engine", cmp.only_engine), ("raw", cmp.only_raw)) for table, r in group if table == "input"]
    if not rows:
        return
    debug_dump(log, "input_mismatches", "\n".join(json.dumps(r, default=str) for r in rows))
    try:
        state.mkdir(parents=True, exist_ok=True)
        with open(state / "input_mismatches.jsonl", "a", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, default=str) + "\n")
        log(f"{len(rows)} input mismatches logged")
    except OSError:
        pass


# ------------------------------------------------------------------ snapshot of RAW's files around the repair
def snapshot(root: Path, rels: list[str], dest: Path) -> None:
    shutil.rmtree(dest, ignore_errors=True)
    for rel in rels:
        src = root / rel
        if src.is_file():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest / rel)


def restore(root: Path, rels: list[str], src: Path) -> None:
    for rel in rels:
        saved = src / rel
        if saved.is_file():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(saved, root / rel)


# ------------------------------------------------------------------ the final message
@dataclass
class Outcome:
    mode: str = "full"
    plan_ok: bool = True
    engine: DivisionResult | None = None
    raw: DivisionResult | None = None
    comparison: Comparison | None = None          # before the repair
    after: Comparison | None = None               # after the repair
    repaired: bool = False
    restored: bool = False
    decisions: list[dict] = field(default_factory=list)
    unjudged: list[str] = field(default_factory=list)      # differences that still have no verdict after the last repair
    rounds: int = 0                                        # repair rounds that ran
    open_issues: list[str] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)
    repair_error: str = ""


def compose_final(summary: str, deliverables: list[str], o: Outcome) -> str:
    """Graders read this next to the files: say what exists, where, how it was checked, and what is still open."""
    lines = [summary.strip() or "Work finished; see the deliverables."]
    if deliverables:
        lines.append("Deliverables: " + ", ".join(deliverables))
    notes = []
    if not o.plan_ok and o.mode != "alone":
        notes.append("The planner failed, so the task was done in one step without a plan.")
    if o.raw is not None and o.raw.stop != "done":
        notes.append(f"The RAW division stopped early ({o.raw.stop}); later steps may be incomplete.")
    if o.mode != "full":
        notes.append(f"No engine cross-check was run (mode {o.mode}): the numbers were not independently checked.")
    elif o.engine is None or not o.engine.usable:
        why = f" ({o.engine.stop})" if o.engine is not None and o.engine.stop != "done" else ""
        notes.append(f"The engine cross-check was not available{why}: the numbers were not independently checked.")
    elif o.comparison is not None:
        c = o.comparison
        if c.agree:
            notes.append(f"Cross-check: the engine division and RAW agree on {c.matched} paired rows "
                         f"(tolerance {c.rtol_inputs:g} on inputs, {c.rtol_results:g} on results). A match means no "
                         "disagreement was found, not that the answer is correct.")
        else:
            n = len(c.diffs) + sum(1 for _ in c.only_engine + c.only_raw)
            if o.repaired:
                tally = {w: sum(1 for d in o.decisions if d.get("wrong_side") == w) for w in ("raw", "engine", "neither", "unclear")}
                rounds = f" in {o.rounds} rounds" if o.rounds > 1 else " once"
                notes.append(f"Cross-check found {n} differences; RAW repaired{rounds} and judged {len(o.decisions)}: RAW wrong "
                             f"{tally['raw']}, engine wrong {tally['engine']}, neither {tally['neither']}, unclear {tally['unclear']}.")
                if o.unjudged:
                    notes.append(f"{len(o.unjudged)} differences have NO verdict: " + " | ".join(t[:120] for t in o.unjudged[:6])
                                 + (f" and {len(o.unjudged) - 6} more" if len(o.unjudged) > 6 else "") + ".")
                if o.restored:
                    notes.append("The repair made the deliverables worse, so the files from before the repair were restored.")
                if o.after is not None and not o.after.agree:
                    left = [d.line() for d in o.after.diffs][:5]
                    notes.append(f"After the repair the two answers still differ on {len(o.after.diffs) + o.after.unmatched_results}"
                                 " items" + (": " + " | ".join(left) if left else "") + ".")
            else:
                notes.append(f"Cross-check found {n} differences and they were NOT repaired"
                             + (f" ({o.repair_error})" if o.repair_error else "") + ".")
    if o.open_issues:
        notes.append("Open findings from the harness's own checks: " + "; ".join(o.open_issues[:8]))
    if o.unverified:
        notes.append("Unverified (no calculator or verifier behind them): " + ", ".join(o.unverified[:12])
                     + (f" and {len(o.unverified) - 12} more" if len(o.unverified) > 12 else ""))
    return "\n\n".join(lines + notes)


# ------------------------------------------------------------------ the run
def solve_blocking(remote: Remote, cfg: Config, client: LLMClient, root: Path) -> str:
    root = Path(root)
    state = root / ".ple"
    state.mkdir(parents=True, exist_ok=True)
    instruction = remote.instruction
    log = remote.log
    mode = pipeline_mode(log)
    tally, out = Tally(), Outcome(mode=mode)
    trace = _make_trace(remote) if os.environ.get("DEBUG_TRACE") == "1" else None   # debugging only
    if trace and hasattr(client, "log_hook"):
        client.log_hook = remote.log

    plan_tools = RemoteToolbox(remote, None, read_only=True, engines=False)   # the planner only reads
    engine_tools = RemoteToolbox(remote, None, read_only=True)                # engines on, nothing written
    raw_tools = RemoteToolbox(remote, None, engines=False)                    # writes files, has no calculators
    env_note = f"ENVIRONMENT\nbash starts in {remote.workdir}."
    modules = probe_modules(remote)
    if modules:
        env_note += "\n" + modules
    helpers = push_helpers(remote)
    if helpers:
        env_note += "\n" + helpers
    engines_note = push_engines(remote)             # the engine division may script with them; RAW only when it is the sole worker
    engine_env = env_note + ("\n" + engines_note if engines_note else "")
    raw_env = engine_env if mode != "full" else env_note

    def usable_left() -> float | None:
        left = remote.time_left()
        return None if left is None else left - WRAP_UP_MARGIN_SEC

    # ---- plan
    plan: Plan | None = None
    if mode != "alone":
        plan = plan_with_retries(client, plan_tools, instruction, cfg.effort_for("extract"), tally=tally, log=log,
                                 time_left=budgeted(usable_left, PLAN_SHARE), trace=trace)
        out.plan_ok = plan is not None
        if plan is None:
            log("Planner failed after all attempts: doing the task in one step without a plan")
    if plan is None:
        plan = single_step_plan(instruction)
    deliverables = [remote.abspath(d) for d in plan.deliverables] or fallback_deliverables(remote, instruction)
    files, _dirs = split_deliverables(remote, deliverables)
    rels = [Mirror.local_rel(d) for d in files]
    brief = plan.brief() if out.plan_ok and mode != "alone" else ""
    steps = plan.work_steps()          # each step with the register items assigned to it
    debug_dump(log, "plan register", "\n".join(i.text() for i in plan.register))
    mirror = Mirror(remote, root)
    input_names = list_input_names(remote) - {Path(r).name.lower() for r in rels}   # before RAW writes anything

    # ---- engine division (first; RAW never sees its work while solving)
    items, scripts = [], {}
    if mode == "full":
        engine_left = budgeted(usable_left, ENGINE_SHARE)
        out.engine = run_division("engine division", client, engine_tools, ENGINE_STEP_SYSTEM, instruction, brief, steps,
                                  cfg.effort_for("design"), tally=tally, time_left=engine_left, trace=trace, log=log,
                                  extra_for_step=lambda step: engine_env)
        if out.engine.usable and out.engine.stop == "done":
            try:
                items = run_checklist(client, engine_tools, instruction, brief, out.engine.inputs, out.engine.results,
                                      cfg.effort_for("extract"), tally=tally, time_left=engine_left, trace=trace)
                scripts = write_verifiers(items, state)
            except (LLMError, ValueError) as e:
                log(f"engine division: no checklist: {e}"[:300])

    # ---- RAW division (second, blind)
    def after_step() -> None:
        mirror.pull(files)
        remote.set_final("Work in progress. Deliverables: " + ", ".join(deliverables))

    def failures_for(step: str) -> str:
        found = retrieve(step)
        return raw_env + ("\n\nKNOWN FAILURE MODES FOR THIS STEP\n" + render_failures(found) if found else "")

    out.raw = run_division("RAW division", client, raw_tools, RAW_STEP_SYSTEM, instruction, brief, steps,
                           cfg.effort_for("design"), tally=tally, time_left=budgeted(usable_left, RAW_SHARE), trace=trace,
                           log=log, extra_for_step=failures_for, after_step=after_step)
    mirror.pull(files)

    # ---- compare, grade, repair
    critic = Critic(root, instruction, rels, inputs=input_names)
    raw_grade: SideGrade | None = None
    if mode == "full":
        usable_engine = out.engine is not None and out.engine.usable
        if usable_engine:
            out.comparison = compare_tables(out.engine.inputs, out.engine.results, out.raw.inputs, out.raw.results)
            log_input_mismatches(out.comparison, state, log)
        raw_grade = grade_side("raw", items=items, scripts=scripts, inputs=out.raw.inputs, results=out.raw.results,
                               root=root, state=state, timeout=cfg.verifier_timeout, read_source=remote.read, critic=critic)
        engine_grade = (grade_side("engine", items=items, scripts=scripts, inputs=out.engine.inputs,
                                   results=out.engine.results, root=empty_root(), state=state,
                                   timeout=cfg.verifier_timeout, read_source=remote.read) if usable_engine else None)
        mark_unsupported(raw_grade, out.raw.results, out.engine.results if out.engine else [], out.comparison)
        debug_dump(log, "comparison (before repair)", out.comparison.render(numbered=True) if out.comparison else "")
        rounds = max(1, int(os.environ.get("PLE_REPAIR_ROUNDS", "2")))     # a second round only while it still makes progress
        cur_cmp, prev_open = out.comparison, None
        for rnd in range(1, rounds + 1):
            blocking = raw_grade.blocking()
            n_open = len(blocking) + (len(cur_cmp.items()) if cur_cmp is not None else 0) + (len(out.unjudged) if rnd > 1 else 0)
            if n_open == 0 or (prev_open is not None and n_open >= prev_open):
                break                                                   # nothing left, or the last round did not help
            left = usable_left()
            if out.raw.stop != "done" or not (left is None or left > STOP_MARGIN_SEC + 120):
                if rnd == 1:
                    out.repair_error = "not enough time left" if out.raw.stop == "done" else f"RAW stopped early ({out.raw.stop})"
                break
            prev_open = n_open
            new_grade = _repair(remote, client, raw_tools, cfg, instruction, brief, deliverables, files, rels, mirror,
                                root, state, out, items, scripts, raw_grade, engine_grade, tally, trace, log, usable_left,
                                cmp=cur_cmp, round_no=rnd, input_names=input_names)
            if new_grade is None:
                break
            raw_grade, cur_cmp = new_grade, out.after

    # ---- final deterministic review of what is delivered
    mirror.pull(files)
    out.open_issues = [i.line() for i in Critic.blocking(critic.review())]
    if raw_grade is not None:
        out.unverified = unverified_quantities(out.raw.results, out.engine.results if out.engine else [],
                                               out.comparison, raw_grade)
    log(f"tokens {tally.tokens}, cost {tally.cost:.3f}; engine {out.engine.steps_done if out.engine else '-'} steps, "
        f"RAW {out.raw.steps_done}/{len(steps)} steps")
    summary = out.raw.notes[-1] if out.raw.notes else ""
    return compose_final(summary, deliverables, out)


def _repair(remote, client, tools, cfg, instruction, brief, deliverables, files, rels, mirror, root, state, out: Outcome,
            items, scripts, raw_grade: SideGrade, engine_grade: SideGrade | None, tally: Tally, trace, log,
            usable_left, cmp: Comparison | None = None, round_no: int = 1,
            input_names: set[str] | None = None) -> SideGrade | None:
    """RAW sees the engine's answer and the grading of both, then repairs (one round; the caller bounds the rounds). Files from before it are kept in case it
    makes things worse. Returns RAW's grade after the repair (None when nothing changed), so the final message is not stale."""
    eng = out.engine if out.engine is not None and out.engine.usable else None
    cmp_text = cmp.render(numbered=True) if cmp else "The engine division produced no usable answer: nothing to compare."
    grading = "\n".join(g.render() for g in (engine_grade, raw_grade) if g is not None)
    user = repair_message(instruction, brief, deliverables, out.raw.inputs, out.raw.results,
                          eng.inputs if eng else [], eng.results if eng else [], cmp_text, grading,
                          input_diff_excerpts(cmp, remote.read))
    before = len(raw_grade.blocking())
    snapshot(root, rels, state / f"pre_repair{round_no}")
    try:
        rep: Repair = run_repair(client, tools, user, cfg.effort_for("design"), tally=tally,
                                 time_left=budgeted(usable_left, 1.0), trace=trace)
    except (LLMError, ValueError) as e:
        out.repair_error = f"the repair failed: {str(e)[:120]}"
        log(f"repair failed: {e}"[:300])
        mirror.pull(files)
        return None
    mirror.pull(files)
    out.repaired, out.rounds = True, round_no
    items_now = cmp.items() if cmp is not None else []
    decisions, unjudged = complete_decisions(client, items_now, rep.decisions, user, cfg.effort_for("extract"), tally, log)
    seen = {d.get("quantity") for d in decisions}
    out.decisions = [d for d in out.decisions if d.get("quantity") not in seen] + decisions   # a later round overrides an earlier one
    out.unjudged = [it["text"] for it in unjudged]
    debug_dump(log, f"repair round {round_no}", "decisions:\n" + "\n".join(json.dumps(d, default=str) for d in decisions)
               + "\nunjudged:\n" + "\n".join(out.unjudged))
    # the repaired answer is judged by the same code, verifiers included; if it is worse, the earlier files come back
    rin, rres = rep.inputs or out.raw.inputs, rep.results or out.raw.results
    after = grade_side("raw", items=items, scripts=scripts, inputs=rin, results=rres, root=root, state=state,
                       timeout=cfg.verifier_timeout, read_source=remote.read,
                       critic=Critic(root, instruction, rels, inputs=input_names))
    if len(after.blocking()) > before:
        restore(root, rels, state / f"pre_repair{round_no}")
        mirror.push(files)
        out.restored = True
        return None
    out.raw.inputs, out.raw.results = rin, rres
    if eng is not None:
        out.after = compare_tables(eng.inputs, eng.results, out.raw.inputs, out.raw.results)
    mark_unsupported(after, out.raw.results, eng.results if eng else [], out.after)
    return after
