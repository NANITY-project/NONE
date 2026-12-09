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
from .instructions import FINISH_JSON, PLAN_SYSTEM
from .llm import LLMClient
from .tester import parse_json_block
from .writer import run_step

MAX_STEPS = 10
MAX_PLAN_TURNS = 25


@dataclass
class Plan:
    requirements: list[str] = field(default_factory=list)
    input_files: list[dict] = field(default_factory=list)
    deliverables: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)

    def brief(self) -> str:
        parts = []
        if self.requirements:
            parts.append("Requirements:\n" + "\n".join(f"- {r}" for r in self.requirements))
        if self.input_files:
            parts.append("Input files:\n" + "\n".join(f"- {f['path']}: {f['holds']}".rstrip(": ") for f in self.input_files))
        if self.deliverables:
            parts.append("Output files:\n" + "\n".join(f"- {d}" for d in self.deliverables))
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


def parse_plan(text: str) -> Plan:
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
    return Plan(_strings(data.get("requirements")), files, _strings(data.get("deliverables")), steps)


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
    return parse_or_fix(client, PLAN_SYSTEM, user, res.text, parse_plan, effort, tally)
