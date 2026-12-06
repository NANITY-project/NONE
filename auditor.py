"""Independent Auditor (Tier 4 item 18).

Fresh context, same model. It sees the spec, the text of the constraints no script could decide, and the
deliverable files. It never sees the Writer's messages or success claims. The controller only calls it when
the pain meter is clean and unverified items remain. After cfg.max_audits audits it stops blocking (audits
cost tokens, and an Auditor that never agrees must not run the budget dry).
"""
from __future__ import annotations

from pathlib import Path

from .checks import CheckResult
from .config import Config
from .controller import AuditOutcome
from .instructions import AUDITOR_SYSTEM
from .llm import LLMClient, LLMError
from .tester import parse_json_block

PER_FILE_CHARS = 12_000
TOTAL_CHARS = 60_000


def describe_file(path: Path, limit: int = PER_FILE_CHARS) -> str:
    """Text for the Auditor: file contents when readable, a structured summary for known binary types."""
    if not path.exists():
        return "(missing)"
    suffix = path.suffix.lower()
    try:
        if suffix == ".stl":
            from .lint import stl_stats
            s = stl_stats(path)
            return "STL stats: " + ", ".join(f"{k}={v}" for k, v in s.items())
        if suffix in (".xlsx", ".xlsm"):
            import openpyxl
            wb = openpyxl.load_workbook(path)   # formulas, not cached values
            out = []
            for ws in wb.worksheets:
                out.append(f"[sheet {ws.title} {ws.dimensions}]")
                for row in ws.iter_rows(min_row=1, max_row=60):
                    cells = [f"{c.coordinate}={c.value!r}" for c in row if c.value is not None]
                    if cells:
                        out.append(" ".join(cells))
            return "\n".join(out)[:limit]
    except Exception as e:
        return f"(could not summarise {suffix} file: {e!r}; {path.stat().st_size} bytes)"
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return f"(binary file, {len(raw)} bytes)"
    return text if len(text) <= limit else text[:limit] + f"\n... [{len(text) - limit} chars omitted]"


class LLMAuditor:
    def __init__(self, client: LLMClient, workdir: str | Path, spec_text: str, deliverables: list[str],
                 cfg: Config):
        self.client, self.workdir, self.spec = client, Path(workdir), spec_text
        self.deliverables, self.cfg = deliverables, cfg
        self.calls = 0

    def _files_block(self) -> str:
        chunks, used = [], 0
        for rel in self.deliverables:
            body = describe_file(self.workdir / rel)
            if used + len(body) > TOTAL_CHARS:
                body = body[:max(TOTAL_CHARS - used, 0)] + "\n... [total size limit reached]"
            used += len(body)
            chunks.append(f"=== {rel} ===\n{body}")
        return "\n\n".join(chunks)

    def audit(self, items: list[CheckResult]) -> AuditOutcome:
        if self.calls >= self.cfg.max_audits:
            return AuditOutcome(passed=True)
        self.calls += 1
        listed = "\n".join(f"- {r.name}: {r.detail}" for r in items)
        user = (f"SPECIFICATION AND STANDARDS\n\n{self.spec}\n\nCONSTRAINTS TO JUDGE\n{listed}\n\n"
                f"DELIVERABLE FILES\n\n{self._files_block()}")
        tokens, cost = 0, 0.0
        for _ in range(2):   # one retry on unparseable output
            try:
                r = self.client.chat(AUDITOR_SYSTEM, [{"role": "user", "content": user}], [],
                                     effort=self.cfg.effort_for("audit"))
            except LLMError:
                break
            tokens += r.tokens_in + r.tokens_out
            cost += self.client.cost(r)
            try:
                d = parse_json_block(r.text)
                issues = [str(i) for i in d.get("issues", [])]
                return AuditOutcome(passed=bool(d.get("passed")) and not issues, issues=issues,
                                    tokens=tokens, cost=cost)
            except (ValueError, AttributeError):
                continue
        # An Auditor that cannot answer must not block the run: accept, the checks already passed.
        return AuditOutcome(passed=True, tokens=tokens, cost=cost)
