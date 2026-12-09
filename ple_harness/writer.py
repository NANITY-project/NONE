"""The model's working loop.

`run_step` is what the pipeline in entry.py uses: ONE step in a FRESH context (system prompt, one user message),
tool turns until the model replies without calling a tool. Nothing is carried between steps except what the caller
puts in the next user message, so input tokens do not grow with the length of the task.

`LLMWriter` below is the older controller-driven writer (one growing conversation); only `cli.py` still uses it.

LLMWriter: implements Writer.step for the controller with a tool-calling model.

One controller step = one burst of model turns (up to cfg.max_tool_turns) ending when the model stops
calling tools. The controller then runs the full check suite and sends failures back via `inbox`.
Context is append-only (stable prefix, so cached-input discounts apply) and is compacted only when the
last request exceeded cfg.context_limit_tokens, or when the endpoint says the context is full.

Optional hooks make it usable against a remote task container:
  post_step    called after every step (the entry point uses it to copy deliverables back for the checks)
  time_left    seconds left before the task deadline, or None; the step stops early when it runs low
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import Callable

from .config import Config
from .controller import StepInput, StepOutput
from .llm import LLMClient, LLMError
from .prompt import Context

MAX_CONSECUTIVE_LLM_ERRORS = 3
MAX_NUDGES = 3
STOP_MARGIN_SEC = 240           # stop starting model calls this close to the deadline
CONTEXT_FULL = re.compile(r"context.?(length|window)|prompt is too long|maximum prompt length"
                          r"|exceed[^.]{0,40}(token|context)", re.I)
CUT_KEEP = 1000                 # characters an old tool result keeps once the context is full
CUT_STOPS = {"length", "max_tokens", "MAX_TOKENS"}


class LLMWriter:
    def __init__(self, client: LLMClient, toolbox, cfg: Config, prefix: str,
                 post_step: Callable[[], None] | None = None,
                 time_left: Callable[[], float | None] | None = None,
                 display_files: list[str] | None = None, trace: Callable[[str], None] | None = None):
        self.client, self.tools, self.cfg = client, toolbox, cfg
        self.trace = trace           # debug only: called with one readable line block per model turn / tool result
        self.ctx = Context(prefix=prefix)
        self.post_step, self.time_left = post_step, time_left
        self.display_files = display_files   # deliverable names as the model should see them
        self.first = True
        self.last_in = 0
        self.llm_errors = 0
        self.last_text = ""          # the model's latest prose, used as the final message
        self._compacted = False

    # ------------------------------------------------------------------ context handling
    def _maybe_compact(self, ledger: str) -> None:
        if self.last_in <= self.cfg.context_limit_tokens or not self.ctx.messages:
            return
        self._compact(ledger)

    def _compact(self, ledger: str) -> None:
        users = [i for i, m in enumerate(self.ctx.messages) if m["role"] == "user"]
        if not users:
            return
        # keep the whole most recent step (from its user message on) so no tool result is orphaned
        keep = len(self.ctx.messages) - users[-1]
        self.ctx.compact("Earlier turns were compacted to save context. Everything done so far is on disk "
                         "in the workspace and in params.json; re-read files you need.", ledger, "", keep_last=keep)
        self.last_in = 0
        self._compacted = True

    def _shorten(self) -> bool:
        """Cut long old tool results (the endpoint said the context is full)."""
        cut = False
        for m in self.ctx.messages:
            if m["role"] == "tool" and len(m["content"]) > 2 * CUT_KEEP:
                m["content"] = m["content"][:CUT_KEEP] + "\n[... cut to save context; run the tool again if needed]"
                cut = True
        return cut

    def _turn_message(self, inp: StepInput) -> str:
        parts: list[str] = []
        if self._compacted and inp.ledger:
            parts.append(inp.ledger)
        self._compacted = False
        if self.first:
            req = ", ".join(self.display_files or self.cfg.required_files) or "(see the task)"
            parts.append(f"Begin the task. Required deliverables: {req}.")
            self.first = False
        elif inp.inbox:
            parts.append("Automated check results after your last step:\n" + "\n".join(f"- {x}" for x in inp.inbox))
        else:
            parts.append("No check failures were reported. If anything remains, continue; otherwise reply with "
                         "a short summary and stop.")
        return "\n\n".join(parts)

    def _trace_turn(self, resp, secs: float) -> None:
        calls = "; ".join(f"{c.name}({json.dumps(c.args)[:150]})" for c in resp.tool_calls)
        self.trace(f"[model {self.client.model}] {secs:.0f}s, {resp.tokens_in} in / {resp.tokens_out} out, "
                   f"stop={resp.stop}\n{resp.text[:2000]}" + (f"\ncalls: {calls}" if calls else ""))

    # ------------------------------------------------------------------ the step
    def step(self, inp: StepInput) -> StepOutput:
        try:
            return self._step(inp)
        finally:
            if self.post_step:
                self.post_step()

    def _step(self, inp: StepInput) -> StepOutput:
        self._maybe_compact(inp.ledger)
        self.ctx.append("user", self._turn_message(inp))
        tokens, cost, sigs, texts = 0, 0.0, [], []
        claims_done, nudges, overflow_retries = False, 0, 0
        for _ in range(self.cfg.max_tool_turns):
            left = self.time_left() if self.time_left else None
            if left is not None and left < STOP_MARGIN_SEC:
                texts.append("(stopped: time is nearly up)")
                break
            call_timeout = None if left is None else max(left - 120, 30)
            try:
                t0 = time.monotonic()
                resp = self.client.chat(self.ctx.prefix, self.ctx.messages, self.tools.specs(),
                                        effort=inp.effort, timeout=call_timeout)
                if self.trace:
                    self._trace_turn(resp, time.monotonic() - t0)
                self.llm_errors = 0
            except LLMError as e:
                if CONTEXT_FULL.search(str(e)) and overflow_retries < 2:
                    overflow_retries += 1
                    self._shorten()
                    self._compact(inp.ledger)
                    continue
                self.llm_errors += 1
                if self.llm_errors >= MAX_CONSECUTIVE_LLM_ERRORS:
                    raise
                return StepOutput(tokens=tokens, cost=cost, tool_sig=f"llm_error:{self.llm_errors}",
                                  notes=f"model call failed: {str(e)[:120]}")
            tokens += resp.tokens_in + resp.tokens_out
            cost += self.client.cost(resp)
            self.last_in = resp.tokens_in
            self.ctx.messages.append(resp.assistant_message())
            if resp.text:
                texts.append(resp.text)
                self.last_text = resp.text
            if not resp.tool_calls:
                cut_off = resp.stop in CUT_STOPS
                if (cut_off or not resp.text.strip()) and nudges < MAX_NUDGES:   # truncated or empty reply
                    nudges += 1
                    self.ctx.append("user", "Your last reply hit the output limit and was discarded. Make shorter "
                                    "tool calls and split large files into several writes." if cut_off
                                    else "Continue the task, and finish with your summary.")
                    continue
                claims_done = True
                break
            nudges = 0
            for c in resp.tool_calls:
                result = self.tools.run(c.name, c.args)
                if self.trace:
                    self.trace(f"[tool {c.name}] {json.dumps(c.args)[:300]}\n-> {result[:600]}")
                sigs.append(f"{c.name}:{json.dumps(c.args, sort_keys=True)}")
                self.ctx.messages.append({"role": "tool", "tool_call_id": c.id, "name": c.name, "content": result})
        sig = hashlib.sha1("|".join(sigs).encode()).hexdigest()[:12] if sigs else ""
        notes = (texts[-1] if texts else "").strip().splitlines()
        return StepOutput(tokens=tokens, cost=cost, tool_sig=sig, claims_done=claims_done,
                          notes=(notes[0][:200] if notes else f"{len(sigs)} tool calls"))


# ====================================================================================== fresh-context steps
@dataclass
class StepResult:
    text: str = ""            # the model's final reply
    tokens: int = 0
    cost: float = 0.0
    turns: int = 0
    stop: str = "done"        # done | max_turns | time


def _trace_turn(trace: Callable[[str], None], client, resp, secs: float) -> None:
    calls = "; ".join(f"{c.name}({json.dumps(c.args)[:150]})" for c in resp.tool_calls)
    trace(f"[model {client.model}] {secs:.0f}s, {resp.tokens_in} in / {resp.tokens_out} out, "
          f"stop={resp.stop}\n{resp.text[:2000]}" + (f"\ncalls: {calls}" if calls else ""))


def _shorten(messages: list[dict]) -> bool:
    """Cut long old tool results (the endpoint said the context is full)."""
    cut = False
    for m in messages:
        if m["role"] == "tool" and len(m["content"]) > 2 * CUT_KEEP:
            m["content"] = m["content"][:CUT_KEEP] + "\n[... cut to save context; run the tool again if needed]"
            cut = True
    return cut


def run_step(client: LLMClient, tools, system: str, user: str, effort: str = "high", *, max_turns: int = 40,
             time_left: Callable[[], float | None] | None = None, trace: Callable[[str], None] | None = None,
             finish: str = "") -> StepResult:
    """One step in a fresh context. `tools` has specs() and run(name, args), or is None for a step with no tools.

    Ends when the model replies without a tool call. If it runs out of turns or time first and `finish` is given,
    one last tool-less call asks for the reply the caller needs (for example the JSON tables). LLMError propagates:
    the client has already waited out transient failures, so what reaches here is not worth retrying in place."""
    messages: list[dict] = [{"role": "user", "content": user}]
    specs = tools.specs() if tools is not None else []
    res = StepResult()
    nudges = overflow = 0

    def ask(use_tools: bool, timeout: float | None = None):
        t0 = time.monotonic()
        r = client.chat(system, messages, specs if use_tools else [], effort=effort, timeout=timeout)
        if trace:
            _trace_turn(trace, client, r, time.monotonic() - t0)
        res.tokens += r.tokens_in + r.tokens_out
        res.cost += client.cost(r)
        messages.append(r.assistant_message())
        return r

    while res.turns < max_turns:
        left = time_left() if time_left else None
        if left is not None and left < STOP_MARGIN_SEC:
            res.stop = "time"
            break
        try:
            r = ask(True, None if left is None else max(left - 120, 30))
        except LLMError as e:
            if CONTEXT_FULL.search(str(e)) and overflow < 2:
                overflow += 1
                if _shorten(messages):
                    continue
            raise
        res.turns += 1
        if r.text:
            res.text = r.text
        if not r.tool_calls:
            if (r.stop in CUT_STOPS or not r.text.strip()) and nudges < MAX_NUDGES:    # truncated or empty reply
                nudges += 1
                messages.append({"role": "user", "content": "Your last reply hit the output limit and was discarded. Make "
                                 "shorter tool calls and split large files into several writes." if r.stop in CUT_STOPS
                                 else "Continue the task, and finish with the reply asked for."})
                continue
            return res
        nudges = 0
        for c in r.tool_calls:
            out = tools.run(c.name, c.args)
            if trace:
                trace(f"[tool {c.name}] {json.dumps(c.args)[:300]}\n-> {out[:600]}")
            messages.append({"role": "tool", "tool_call_id": c.id, "name": c.name, "content": out})
    else:
        res.stop = "max_turns"
    left = time_left() if time_left else None
    if finish and (left is None or left > 60):
        messages.append({"role": "user", "content": finish})
        r = ask(False, None if left is None else max(left - 30, 30))
        if r.text:
            res.text = r.text
    return res
