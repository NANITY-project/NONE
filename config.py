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

    # --- LLM access (evaluator proxy). Env var names are assumptions: override if the kit differs.
    provider: str = "anthropic"          # openai | anthropic | gemini
    base_url: str = ""                   # empty -> read base_url_env, then the vendor default
    base_url_env: str = ""               # empty -> OPENAI_BASE_URL / ANTHROPIC_BASE_URL / GEMINI_BASE_URL
    api_key_env: str = ""                # empty -> OPENAI_API_KEY / ANTHROPIC_API_KEY / GEMINI_API_KEY
    price_in_per_m: float = 0.0          # USD per 1M input tokens (0 = cost budget never trips)
    price_out_per_m: float = 0.0         # USD per 1M output tokens
    max_output_tokens: int = 16_000
    effort_extra: dict[str, dict] = field(default_factory=dict)  # effort level -> extra request-body fields
    body_extra: dict = field(default_factory=dict)               # extra fields on every request
    request_timeout: int = 600

    # --- writer / tools / auditor
    max_tool_turns: int = 15             # model turns inside one controller step
    bash_timeout: int = 300
    context_limit_tokens: int = 150_000  # compact when the last request exceeded this
    verifier_timeout: int = 60
    max_audits: int = 3                  # after this many audits the Auditor stops blocking

    def effort_for(self, phase: str) -> str:
        return self.effort.get(phase, "medium")

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        return cls(**json.loads(Path(path).read_text()))

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=2))
