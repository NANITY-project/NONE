"""One config file: model, effort per phase, budgets, required files."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Config:
    model: str = "unset"
    # Effort routing: cheap for plumbing, expensive for design decisions.
    effort: dict[str, str] = field(default_factory=lambda: {
        "extract": "high", "plan": "high", "design": "high",
        "plumbing": "low", "fix": "medium", "audit": "high",
    })
    max_tokens: int = 2_000_000
    max_cost_usd: float = 20.0
    max_seconds: float = 5.5 * 3600      # Stage 2 limit is 6h per task; keep a margin
    max_retries: int = 3                 # per failing check
    stuck_window: int = 3
    max_stuck_events: int = 2
    required_files: list[str] = field(default_factory=list)
    deliverables: list[str] = field(default_factory=list)  # snapshotted; defaults to required_files

    def effort_for(self, phase: str) -> str:
        return self.effort.get(phase, "medium")

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        return cls(**json.loads(Path(path).read_text()))

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=2))
