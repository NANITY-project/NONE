"""A division works through the plan's steps. Every step starts with an empty history.

A step sees only: the original task, the brief, its own step, and the values saved by earlier steps (the two
tables). The task wins if the brief disagrees. Input tokens add up because every model turn resends the history,
so short histories matter more than the cost of the planning call.

`run_division` is the same loop for the engine division (engines, read-only) and the RAW division (writes files,
no engines, failure entries matched to each step). `run_checklist` and `run_repair` are the engine division's last
step and RAW's one repair.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from .grade import parse_checklist
from .instructions import ENGINE_CHECKLIST_SYSTEM, FINISH_JSON, REPAIR_SYSTEM
from .llm import LLMClient, LLMError
from .tables import Row, merge_rows, parse_rows, parse_step_reply, render_rows
from .tester import parse_json_block
from .writer import STOP_MARGIN_SEC, StepResult, run_step

DEFAULT_MAX_TURNS = 40


@dataclass
class Tally:
    tokens: int = 0
    cost: float = 0.0

    def add(self, r: StepResult | None, tokens: int = 0, cost: float = 0.0) -> None:
        self.tokens += (r.tokens if r else 0) + tokens
        self.cost += (r.cost if r else 0.0) + cost


@dataclass
class DivisionResult:
    name: str
    inputs: list[Row] = field(default_factory=list)
    results: list[Row] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    steps_done: int = 0
    steps_failed: int = 0
    stop: str = "done"          # done | time | model_error: ...

    @property
    def usable(self) -> bool:
        return bool(self.inputs or self.results)


def budgeted(time_left: Callable[[], float | None], share: float) -> Callable[[], float | None]:
    """A time_left of its own: at most `share` of what remains now, and never more than the task has left."""
    start = time_left()
    if start is None:
        return lambda: None
    limit, t0 = max(start * share, 0.0), time.monotonic()
    return lambda: min(time_left() or 0.0, limit - (time.monotonic() - t0))


# ------------------------------------------------------------------ messages
def step_message(instruction: str, brief: str, n: int, total: int, step: str, inputs: list[Row], results: list[Row],
                 extra: str = "") -> str:
    parts = [f"TASK\n\n{instruction}"]
    if brief:
        parts.append(f"BRIEF (the task above wins if they disagree)\n\n{brief}")
    parts.append(f"YOUR STEP ({n} of {total})\n\n{step}")
    parts.append("VALUES SAVED BY EARLIER STEPS\n\ninputs:\n" + render_rows(inputs, True)
                 + "\n\nresults:\n" + render_rows(results, False))
    if extra:
        parts.append(extra)
    return "\n\n".join(parts)


def parse_or_fix(client: LLMClient, system: str, user: str, text: str, parser: Callable[[str], object], effort: str,
                 tally: Tally):
    """parser(text), or one cheap retry that shows the model only its own unusable reply (not the whole transcript)."""
    try:
        return parser(text)
    except ValueError as e:
        msgs = [{"role": "user", "content": user}, {"role": "assistant", "content": text or "(no reply)"},
                {"role": "user", "content": f"That was not usable ({e}). {FINISH_JSON}"}]
        r = client.chat(system, msgs, [], effort=effort)
        tally.add(None, r.tokens_in + r.tokens_out, client.cost(r))
        return parser(r.text)


# ------------------------------------------------------------------ the loop over the steps
def run_division(name: str, client: LLMClient, tools, system: str, instruction: str, brief: str, steps: list[str],
                 effort: str, *, tally: Tally, time_left: Callable[[], float | None] = lambda: None,
                 trace: Callable[[str], None] | None = None, log: Callable[[str], None] = lambda m: None,
                 max_turns: int = DEFAULT_MAX_TURNS, extra_for_step: Callable[[str], str] | None = None,
                 after_step: Callable[[], None] | None = None) -> DivisionResult:
    """after_step runs after every step that reached the model (the entry point copies deliverables back with it)."""
    out = DivisionResult(name)
    for n, step in enumerate(steps, 1):
        left = time_left()
        if left is not None and left < STOP_MARGIN_SEC + 60:
            out.stop = "time"
            log(f"{name}: stopping before step {n}/{len(steps)}: not enough time left")
            break
        user = step_message(instruction, brief, n, len(steps), step, out.inputs, out.results,
                            extra_for_step(step) if extra_for_step else "")
        try:
            res = run_step(client, tools, system, user, effort, max_turns=max_turns, time_left=time_left,
                           trace=trace, finish=FINISH_JSON)
            tally.add(res)
            if after_step:
                after_step()
            inputs, results, note = parse_or_fix(client, system, user, res.text, parse_step_reply, effort, tally)
        except LLMError as e:
            out.stop = f"model_error: {str(e)[:150]}"
            log(f"{name}: step {n}/{len(steps)} stopped: {e}"[:300])
            break
        except ValueError as e:                          # no usable tables from this step: its files are still on disk
            out.steps_failed += 1
            log(f"{name}: step {n}/{len(steps)} gave no usable tables: {e}"[:300])
            continue
        out.inputs, out.results = merge_rows(out.inputs, inputs), merge_rows(out.results, results)
        out.steps_done += 1
        if note:
            out.notes.append(note)
        if res.stop == "time":
            out.stop = "time"
            break
    return out


# ------------------------------------------------------------------ engine division, last step: checklist + verifiers
def run_checklist(client: LLMClient, tools, instruction: str, brief: str, inputs: list[Row], results: list[Row],
                  effort: str, *, tally: Tally, time_left: Callable[[], float | None] = lambda: None,
                  trace: Callable[[str], None] | None = None, max_turns: int = 20) -> list[dict]:
    """The checklist and its verifiers. Needs a model, so it belongs to the engine division. [] when it cannot be built."""
    user = step_message(instruction, brief, 1, 1, "Write the checklist and the verifiers.", inputs, results)
    res = run_step(client, tools, ENGINE_CHECKLIST_SYSTEM, user, effort, max_turns=max_turns, time_left=time_left,
                   trace=trace, finish=FINISH_JSON.replace("the JSON object described", "the JSON object with the checklist items described"))
    tally.add(res)
    return parse_or_fix(client, ENGINE_CHECKLIST_SYSTEM, user, res.text, parse_checklist, effort, tally)


# ------------------------------------------------------------------ RAW repair, once
@dataclass
class Repair:
    inputs: list[Row]
    results: list[Row]
    decisions: list[dict]
    note: str = ""


def _parse_repair(text: str) -> Repair:
    data = parse_json_block(text)
    if not isinstance(data, dict) or not ({"inputs", "results", "decisions"} & set(data)):
        raise ValueError("the reply has no JSON object with 'inputs', 'results' and 'decisions'")
    dec = [d for d in data.get("decisions") or [] if isinstance(d, dict)]
    return Repair(parse_rows(data.get("inputs")), parse_rows(data.get("results")), dec, str(data.get("note", "")).strip())


VERDICTS = ("raw", "engine", "neither", "unclear")


def judged_ids(items: list[dict], decisions: list[dict]) -> dict[int, dict]:
    """Which numbered differences have a usable decision. A decision counts when its id is in the list and wrong_side is
    one of the four verdicts; with no id, the quantity name pairs it with the item that has that name (once)."""
    from .tables import norm_name
    by_id = {it["id"]: it for it in items}
    by_name: dict[str, list[int]] = {}
    for it in items:
        by_name.setdefault(norm_name(it["quantity"]), []).append(it["id"])
    out: dict[int, dict] = {}
    for d in decisions:
        side = str(d.get("wrong_side", "")).strip().lower()
        if side not in VERDICTS:
            continue
        try:
            n = int(d["id"]) if d.get("id") not in (None, "") else None
        except (TypeError, ValueError):
            n = None
        if n is None:
            free = [i for i in by_name.get(norm_name(str(d.get("quantity", ""))), []) if i not in out]
            n = free[0] if free else None
        if n in by_id and n not in out:
            out[n] = {**d, "id": n, "wrong_side": side}
    return out


def complete_decisions(client: LLMClient, items: list[dict], decisions: list[dict], context: str, effort: str, tally: Tally,
                       log: Callable[[str], None] = lambda m: None) -> tuple[list[dict], list[dict]]:
    """(decisions that cover as many ids as possible, items still without a verdict). One tool-less follow-up for the ids
    the repair skipped; it sees the comparison and the repair's own note, not a new investigation. Never raises."""
    done = judged_ids(items, decisions)
    missing = [it for it in items if it["id"] not in done]
    if missing:
        ask = ("You gave no decision for these numbered differences. Reply with ONLY a JSON list, one object per number: "
               '{"id": n, "wrong_side": "raw" | "engine" | "neither" | "unclear", "reason": "one line"}. '
               "Use \"unclear\" when you could not decide; do not leave a number out.\n\n"
               + "\n".join(f"#{it['id']} {it['text']}" for it in missing))
        try:
            r = client.chat(REPAIR_SYSTEM, [{"role": "user", "content": context}, {"role": "assistant", "content": "(repair done)"},
                                            {"role": "user", "content": ask}], [], effort=effort)
            tally.add(None, r.tokens_in + r.tokens_out, client.cost(r))
            data = parse_json_block(r.text)
            if isinstance(data, dict):
                data = data.get("decisions") or []
            extra = [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []
            done = judged_ids(items, decisions + extra)
        except Exception as e:                           # the verdicts are bookkeeping: a failure must not undo the repair
            log(f"verdict follow-up failed: {e}"[:300])
    final = [done[it["id"]] for it in items if it["id"] in done]
    return final, [it for it in items if it["id"] not in done]


def repair_message(instruction: str, brief: str, deliverables: list[str], raw_in: list[Row], raw_res: list[Row],
                   eng_in: list[Row], eng_res: list[Row], comparison: str, grading: str, excerpts: str = "") -> str:
    return "\n\n".join([
        f"TASK\n\n{instruction}",
        f"BRIEF (the task above wins if they disagree)\n\n{brief}" if brief else "",
        "DELIVERABLES (yours; fix them in place)\n" + "\n".join(f"- {d}" for d in deliverables),
        "YOUR TABLES (RAW)\n\ninputs:\n" + render_rows(raw_in, True) + "\n\nresults:\n" + render_rows(raw_res, False),
        "THE ENGINE DIVISION'S TABLES\n\ninputs:\n" + render_rows(eng_in, True) + "\n\nresults:\n" + render_rows(eng_res, False),
        f"COMPARISON BY CODE\n\n{comparison}",
        f"TEXT AROUND EACH SIDE'S CITATION, for the inputs that differ\n\n{excerpts}" if excerpts else "",
        f"GRADING OF BOTH\n\n{grading}"]).replace("\n\n\n\n", "\n\n")


def run_repair(client: LLMClient, tools, user: str, effort: str, *, tally: Tally,
               time_left: Callable[[], float | None] = lambda: None, trace: Callable[[str], None] | None = None,
               max_turns: int = DEFAULT_MAX_TURNS) -> Repair:
    res = run_step(client, tools, REPAIR_SYSTEM, user, effort, max_turns=max_turns, time_left=time_left, trace=trace,
                   finish=FINISH_JSON)
    tally.add(res)
    return parse_or_fix(client, REPAIR_SYSTEM, user, res.text, _parse_repair, effort, tally)
