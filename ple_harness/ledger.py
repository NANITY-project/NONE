"""Tried-approaches ledger and budget/stuck control."""
from __future__ import annotations

import time
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path


class Ledger:
    """Append-only 'tried X, failed because Y' log, re-injected after compaction."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.entries: list[str] = []
        if self.path.exists():
            self.entries = [l for l in self.path.read_text().splitlines() if l.strip()]

    def add(self, entry: str) -> bool:
        entry = entry.strip()
        if entry in self.entries:
            return False
        self.entries.append(entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("\n".join(self.entries) + "\n")
        return True

    def render(self) -> str:
        if not self.entries:
            return ""
        return "TRIED AND FAILED (do not repeat these):\n" + "\n".join(f"- {e}" for e in self.entries)


@dataclass
class Budget:
    max_tokens: int
    max_cost_usd: float
    max_seconds: float
    max_retries: int = 3
    tokens: int = 0
    cost: float = 0.0
    started: float = field(default_factory=time.monotonic)
    fail_counts: Counter = field(default_factory=Counter)

    def add(self, tokens: int, cost: float) -> None:
        self.tokens += tokens
        self.cost += cost

    def exceeded(self) -> str | None:
        if self.tokens >= self.max_tokens:
            return "token budget exhausted"
        if self.cost >= self.max_cost_usd:
            return "cost budget exhausted"
        if time.monotonic() - self.started >= self.max_seconds:
            return "time budget exhausted"
        return None

    def note_failure(self, name: str) -> int:
        self.fail_counts[name] += 1
        return self.fail_counts[name]

    def capped(self, name: str) -> bool:
        return self.fail_counts[name] > self.max_retries


class StuckDetector:
    """Stuck = same tool call repeated, or pain score flat for N iterations."""

    def __init__(self, window: int = 3):
        self.window = window
        self.sigs: deque[str] = deque(maxlen=window)
        self.scores: deque[float] = deque(maxlen=window)

    def record(self, tool_sig: str, score: float) -> bool:
        self.sigs.append(tool_sig)
        self.scores.append(score)
        if len(self.sigs) < self.window:
            return False
        same_call = bool(tool_sig) and len(set(self.sigs)) == 1
        flat = len(set(self.scores)) == 1 and self.scores[-1] > 0
        if same_call or flat:
            self.sigs.clear()
            self.scores.clear()
            return True
        return False
