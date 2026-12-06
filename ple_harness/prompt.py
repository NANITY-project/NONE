"""Cache-friendly context: stable prefix, append-only messages, ledger re-injected on compaction."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Context:
    prefix: str                              # system prompt, spec, standards, params schema: never edited
    messages: list[dict] = field(default_factory=list)

    def append(self, role: str, content: str) -> None:
        self.messages.append({"role": role, "content": content})

    def compact(self, summary: str, ledger_text: str, plan_text: str = "", keep_last: int = 2) -> None:
        """Replace old messages with a summary. The prefix is untouched so the cache still hits.
        The ledger is always re-injected so tried-and-failed approaches survive compaction."""
        tail = self.messages[-keep_last:] if keep_last else []
        head = "\n\n".join(x for x in (summary, ledger_text, plan_text) if x)
        self.messages = [{"role": "user", "content": head}] + tail

    def render(self) -> list[dict]:
        return [{"role": "system", "content": self.prefix}] + self.messages
