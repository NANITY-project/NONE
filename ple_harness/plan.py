"""The plan: the brief every division starts from.

The planner reads the task and its input files (read only), divides the work and stops. It solves nothing.
Its brief lists the requirements, the input files and what each holds, the output files and the steps in order.
Each division starts with an empty history; the original task stays beside the brief and wins if they disagree.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from .division import Tally, parse_or_fix
from .critic import quote_in_text
from .instructions import FINISH_JSON, PLAN_SYSTEM
from .llm import LLMClient
from .tester import parse_json_block
from .writer import run_step

MAX_STEPS = 10
MAX_PLAN_TURNS = 25


ORIGINAL_CHARS, GUIDANCE_CHARS = 600, 1200


@dataclass
class RegItem:
    """One individual requirement (often one file out of many), assigned to one step.
    `original` is the task's own wording; `details` is guidance the task does not give: how to do it, where the data is,
    set-up notes, pitfalls. Code checks that `original` really occurs in the task text (`verified`)."""
    id: str
    original: str = ""
    details: str = ""
    file: str = ""
    step: int = 0                 # 1-based; 0 until assigned
    verified: bool = False

    def text(self) -> str:
        head = f"[{self.id}]" + (f" file: {self.file}" if self.file else "")
        lines = [head]
        if self.original:
            note = "" if self.verified else " (planner's wording, not found verbatim in the task)"
            lines.append(f"  task says{note}: \"{self.original[:ORIGINAL_CHARS]}\"")
        if self.details:
            lines.append(f"  guidance: {self.details[:GUIDANCE_CHARS]}")
        return "\n".join(lines)


@dataclass
class Plan:
    requirements: list[str] = field(default_factory=list)
    input_files: list[dict] = field(default_factory=list)
    deliverables: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    register: list[RegItem] = field(default_factory=list)

    def items_for(self, n: int) -> list[RegItem]:
        return [i for i in self.register if i.step == n]

    def work_steps(self) -> list[str]:
        """The steps as the workers see them: the step sentence, then every register item assigned to it (the task's own
        words first, then guidance). Without a register this is just `steps`."""
        head = ("\n\nREGISTER ITEMS FOR THIS STEP (deliver each one; 'task says' is the task's own wording, "
                "'guidance' is how to go about it)\n")
        out = []
        for n, step in enumerate(self.steps, 1):
            items = self.items_for(n)
            out.append(step + head + "\n".join(i.text() for i in items) if items else step)
        return out

    def brief(self) -> str:
        parts = []
        if self.requirements:
            parts.append("Requirements:\n" + "\n".join(f"- {r}" for r in self.requirements))
        if self.input_files:
            parts.append("Input files:\n" + "\n".join(f"- {f['path']}: {f['holds']}".rstrip(": ") for f in self.input_files))
        if self.deliverables:
            parts.append("Output files:\n" + "\n".join(f"- {d}" for d in self.deliverables))
        if self.register:
            parts.append("Register (every individual requirement, and the step that delivers it):\n" + "\n".join(
                f"- [{i.id}] step {i.step}" + (f", {i.file}" if i.file else "") + (": " + i.details.split(". ")[0][:100] if i.details else "")
                for i in self.register))
        parts.append("Steps, in order:\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(self.steps, 1)))
        return "\n\n".join(parts)


def _strings(raw) -> list[str]:
    out = []
    for x in raw if isinstance(raw, list) else []:
        if isinstance(x, dict):
            x = x.get("step") or x.get("title") or x.get("do") or x.get("text") or ""
        if isinstance(x, str) and x.strip():
            out.append(re.sub(r"^\s*\d+[.)]\s*", "", x.strip()))
    return out


def _register(raw, n_steps: int, deliverables: list[str], instruction: str) -> list[RegItem]:
    items: list[RegItem] = []
    for k, x in enumerate(raw if isinstance(raw, list) else [], 1):
        if not isinstance(x, dict):
            continue
        original = str(x.get("original") or x.get("task_says") or "").strip()
        details = str(x.get("details") or x.get("guidance") or x.get("how") or "").strip()
        file = str(x.get("file") or "").strip()
        if not (original or details or file):
            continue
        try:
            step = int(x.get("step") or 0)
        except (TypeError, ValueError):
            step = 0
        item = RegItem(str(x.get("id") or f"R{k}").strip() or f"R{k}", original, details, file,
                       step if 1 <= step <= n_steps else n_steps)         # unassigned or out of range: the last step
        item.verified = bool(original and instruction and quote_in_text(original, instruction))
        items.append(item)
    seen = set()
    for it in items:                                                      # ids must be unique: reports refer to them
        base, n = it.id, 2
        while it.id in seen:
            it.id, n = f"{base}-{n}", n + 1
        seen.add(it.id)
    named = " ".join(i.file for i in items)
    for d in deliverables:                                                # a required file with no item of its own is added
        if d not in named:
            items.append(RegItem(f"F{len(items) + 1}", details="Produce this deliverable file with real, complete content.",
                                 file=d, step=n_steps))
    return items


def parse_plan(text: str, instruction: str = "") -> Plan:
    data = parse_json_block(text)
    if not isinstance(data, dict):
        raise ValueError("the plan is not a JSON object")
    steps = _strings(data.get("steps"))[:MAX_STEPS]
    if not steps:
        raise ValueError("the plan has no steps")
    files = []
    for f in data.get("input_files") or []:
        if isinstance(f, dict) and str(f.get("path", "")).strip():
            files.append({"path": str(f["path"]).strip(), "holds": str(f.get("holds", "")).strip()})
        elif isinstance(f, str) and f.strip():
            files.append({"path": f.strip(), "holds": ""})
    deliverables = _strings(data.get("deliverables"))
    return Plan(_strings(data.get("requirements")), files, deliverables, steps,
                _register(data.get("register"), len(steps), deliverables, instruction) if data.get("register") else [])


def single_step_plan(instruction: str) -> Plan:
    """No planner (mode `alone`, or the planner failed): one step, the whole task, no brief."""
    return Plan(steps=["Do the whole task: write every required deliverable."])


def run_planner(client: LLMClient, tools, instruction: str, effort: str, *, tally: Tally,
                time_left: Callable[[], float | None] = lambda: None,
                trace: Callable[[str], None] | None = None) -> Plan:
    """The plan, or ValueError / LLMError when none could be made (the caller then falls back to one step)."""
    user = f"TASK\n\n{instruction}"
    res = run_step(client, tools, PLAN_SYSTEM, user, effort, max_turns=MAX_PLAN_TURNS, time_left=time_left,
                   trace=trace, finish=FINISH_JSON)
    tally.add(res)
    return parse_or_fix(client, PLAN_SYSTEM, user, res.text, lambda t: parse_plan(t, instruction), effort, tally)
