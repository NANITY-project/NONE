"""LLMWriter: implements Writer.step for the controller with a tool-calling model.

One controller step = one burst of model turns (up to cfg.max_tool_turns) ending when the model stops
calling tools. The controller then runs the full check suite and sends failures back via `inbox`.
Context is append-only (stable prefix, so cached-input discounts apply) and is compacted only when the
last request exceeded cfg.context_limit_tokens.
"""
from __future__ import annotations

import hashlib
import json

from .config import Config
from .controller import StepInput, StepOutput
from .llm import LLMClient, LLMError
from .prompt import Context
from .tools import Toolbox

MAX_CONSECUTIVE_LLM_ERRORS = 3


class LLMWriter:
    def __init__(self, client: LLMClient, toolbox: Toolbox, cfg: Config, prefix: str):
        self.client, self.tools, self.cfg = client, toolbox, cfg
        self.ctx = Context(prefix=prefix)
        self.first = True
        self.last_in = 0
        self.llm_errors = 0
        self._compacted = False

    # ------------------------------------------------------------------ context handling
    def _maybe_compact(self, ledger: str) -> None:
        if self.last_in <= self.cfg.context_limit_tokens or not self.ctx.messages:
            return
        users = [i for i, m in enumerate(self.ctx.messages) if m["role"] == "user"]
        if not users:
            return
        # keep the whole most recent step (from its user message on) so no tool result is orphaned
        keep = len(self.ctx.messages) - users[-1]
        self.ctx.compact("Earlier turns were compacted to save context. Everything done so far is on disk "
                         "in the workspace and in params.json; re-read files you need.", ledger, "", keep_last=keep)
        self.last_in = 0
        self._compacted = True

    def _turn_message(self, inp: StepInput) -> str:
        parts: list[str] = []
        if self._compacted and inp.ledger:
            parts.append(inp.ledger)
        self._compacted = False
        if self.first:
            req = ", ".join(self.cfg.required_files) or "(none listed)"
            parts.append(f"Begin the task. Required deliverables: {req}. Task files are under ./task/.")
            self.first = False
        elif inp.inbox:
            parts.append("Automated check results after your last step:\n" + "\n".join(f"- {x}" for x in inp.inbox))
        else:
            parts.append("No check failures were reported. If anything remains, continue; otherwise reply with "
                         "a short summary and stop.")
        return "\n\n".join(parts)

    # ------------------------------------------------------------------ the step
    def step(self, inp: StepInput) -> StepOutput:
        self._maybe_compact(inp.ledger)
        self.ctx.append("user", self._turn_message(inp))
        tokens, cost, sigs, texts = 0, 0.0, [], []
        claims_done = False
        for _ in range(self.cfg.max_tool_turns):
            try:
                resp = self.client.chat(self.ctx.prefix, self.ctx.messages, self.tools.specs(), effort=inp.effort)
                self.llm_errors = 0
            except LLMError as e:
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
            if not resp.tool_calls:
                claims_done = True
                break
            for c in resp.tool_calls:
                result = self.tools.run(c.name, c.args)
                sigs.append(f"{c.name}:{json.dumps(c.args, sort_keys=True)}")
                self.ctx.messages.append({"role": "tool", "tool_call_id": c.id, "name": c.name, "content": result})
        sig = hashlib.sha1("|".join(sigs).encode()).hexdigest()[:12] if sigs else ""
        notes = (texts[-1] if texts else "").strip().splitlines()
        return StepOutput(tokens=tokens, cost=cost, tool_sig=sig, claims_done=claims_done,
                          notes=(notes[0][:200] if notes else f"{len(sigs)} tool calls"))
