"""DEBUG ONLY: rotate between models when one is rate limited, unavailable or cut off.

Enabled by DEBUG_FALLBACK_MODELS="model-a,model-b" (same endpoint and key as MODEL_NAME). Unset, which is how
the competition entry runs, none of this is used and the harness stays on one model.
"""
from __future__ import annotations

import re
import sys
import time

from .llm import LLMClient, LLMError

MAX_COOLDOWN = 3600.0       # a spent daily quota keeps failing: back off up to an hour
MAX_TOTAL_WAIT = 1800.0     # give up when no model has answered after waiting this long in one call


class FailoverClient(LLMClient):
    def __init__(self, *args, fallbacks: list[str], clock=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.models = list(dict.fromkeys([self.model, *fallbacks]))
        self.retry_waits = self.overload_waits = ()      # switch at once instead of waiting on one model
        self._clock = clock or time.monotonic
        self._until: dict[str, float] = {}
        self._fails: dict[str, int] = {}
        self._dead: set[str] = set()
        self.log_hook = None              # optional: the entry point routes messages to the evaluator log too
        self._log(f"enabled, models in order: {', '.join(self.models)}")

    def chat(self, system, messages, tools=None, effort="medium", timeout=None):
        waited, last = 0.0, ""
        while True:
            alive = [m for m in self.models if m not in self._dead]
            if not alive:
                raise LLMError(f"every fallback model is unavailable: {last}")
            now = self._clock()
            ready = [m for m in alive if self._until.get(m, 0.0) <= now]
            if not ready:
                delay = max(min(self._until[m] for m in alive) - now, 1.0)
                if waited + delay > MAX_TOTAL_WAIT:
                    raise LLMError(f"all models still failing after {waited:.0f}s: {last}", transient=True)
                self._log(f"all models cooling down, waiting {delay:.0f}s")
                self._sleep(delay)
                waited += delay
                continue
            # stay on the current model while it works; otherwise take the first ready one in list order
            self.model = self.model if self.model in ready else ready[0]
            try:
                r = super().chat(system, messages, tools, effort, timeout)
                self._fails.pop(self.model, None)
                return r
            except LLMError as e:
                last = str(e)[:300]
                self._penalise(self.model, e)

    def _penalise(self, model: str, e: LLMError) -> None:
        text = str(e)
        code = re.search(r"HTTP (\d{3})", text)
        code = int(code.group(1)) if code else 0
        if code == 404:
            self._dead.add(model)
            self._log(f"{model}: not found, dropped for this run")
            return
        if not (e.transient or text.startswith("unexpected ")):
            raise e                       # bad request or bad key: switching would only hide the bug
        n = self._fails[model] = self._fails.get(model, 0) + 1
        cool = min((60.0 if code == 429 else 30.0) * 2 ** (n - 1), MAX_COOLDOWN)
        self._until[model] = self._clock() + cool
        self._log(f"{model}: {text[:160]} -> resting {cool:.0f}s")

    def _log(self, msg: str) -> None:
        print(f"[failover] {msg}", file=sys.stderr, flush=True)
        if self.log_hook:
            self.log_hook(f"[failover] {msg}")
