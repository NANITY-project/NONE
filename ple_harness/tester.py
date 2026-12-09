"""Checklist-first Tester (Tier 2 item 6), executable verifiers (item 7) and the Planner.

The Tester runs in a fresh context and sees only the spec and standards, never a design or the Writer.
Each checklist item becomes a check in the Registry:
  * with a verifier script  -> run it; the script's JSON verdict is the check result
  * without one             -> goes to the `unverified` bucket (the Auditor looks at those)
A verifier that crashes, times out or prints garbage is UNVERIFIED, not failed: a Tester bug must not
be able to block the Writer forever. The Auditor then decides.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .checks import CheckContext, CheckResult, Registry
from .instructions import PLANNER_SYSTEM, TESTER_REMOTE_SYSTEM, TESTER_SYSTEM
from .llm import LLMClient, LLMError


# ------------------------------------------------------------------ JSON handling
def parse_json_block(text: str) -> Any:
    """Parse JSON that may be wrapped in code fences or surrounded by prose."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S).strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    for open_c, close_c in (("[", "]"), ("{", "}")):
        i, j = t.find(open_c), t.rfind(close_c)
        if i != -1 and j > i:
            try:
                return json.loads(t[i:j + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("no JSON found")


def normalise_checklist(raw: Any) -> list[dict]:
    if isinstance(raw, dict):
        raw = raw.get("items") or raw.get("checklist") or raw.get("constraints") or []
    if not isinstance(raw, list):
        raise ValueError("checklist is not a list")
    items, seen = [], set()
    for n, it in enumerate(raw, 1):
        if not isinstance(it, dict) or not str(it.get("text", "")).strip():
            continue
        cid = re.sub(r"[^A-Za-z0-9_]", "", str(it.get("id") or f"C{n}")) or f"C{n}"
        while cid in seen:
            cid += "x"
        seen.add(cid)
        ver = it.get("verifier")
        items.append({"id": cid, "text": str(it["text"]).strip(), "hard": bool(it.get("hard", True)),
                      "verifier": ver if isinstance(ver, str) and ver.strip() else None})
    if not items:
        raise ValueError("checklist is empty")
    return items


# ------------------------------------------------------------------ Tester
def extract_checklist(client: LLMClient, spec_text: str, required_files: list[str],
                      effort: str = "high") -> tuple[list[dict], int, float]:
    """Returns (items, tokens, cost). One retry if the reply is not valid JSON."""
    user = (f"Required deliverable files: {', '.join(required_files) or '(not specified)'}\n\n"
            f"SPECIFICATION AND STANDARDS\n\n{spec_text}")
    msgs = [{"role": "user", "content": user}]
    tokens, cost = 0, 0.0
    for attempt in range(2):
        r = client.chat(TESTER_SYSTEM, msgs, [], effort=effort)
        tokens += r.tokens_in + r.tokens_out
        cost += client.cost(r)
        try:
            return normalise_checklist(parse_json_block(r.text)), tokens, cost
        except ValueError as e:
            msgs = msgs + [{"role": "assistant", "content": r.text},
                           {"role": "user", "content": f"That was not usable ({e}). Return ONLY the JSON array."}]
    raise LLMError("Tester did not return a usable checklist")


MAX_EXPLORE_TURNS = 25
EXPLORE_RESULT_CHARS = 8000


def explore_and_extract(client: LLMClient, toolbox, instruction: str, effort: str = "high",
                        max_turns: int = MAX_EXPLORE_TURNS) -> tuple[list[str], list[dict], int, float]:
    """Remote-mode Tester: explore the project files with read-only tools, then return
    (deliverable paths, checklist items, tokens, cost). Fresh context, never sees a design."""
    msgs: list[dict] = [{"role": "user", "content": f"TASK\n\n{instruction}"}]
    tokens, cost = 0, 0.0
    tools = toolbox.specs()
    for _ in range(max_turns):
        r = client.chat(TESTER_REMOTE_SYSTEM, msgs, tools, effort=effort)
        tokens, cost = tokens + r.tokens_in + r.tokens_out, cost + client.cost(r)
        msgs.append(r.assistant_message())
        if not r.tool_calls:
            break
        for c in r.tool_calls:
            out = toolbox.run(c.name, c.args)[:EXPLORE_RESULT_CHARS]
            msgs.append({"role": "tool", "tool_call_id": c.id, "name": c.name, "content": out})
    else:
        msgs.append({"role": "user", "content": "Stop exploring now and return the JSON object."})
        r = client.chat(TESTER_REMOTE_SYSTEM, msgs, [], effort=effort)
        tokens, cost = tokens + r.tokens_in + r.tokens_out, cost + client.cost(r)
        msgs.append(r.assistant_message())
    for attempt in range(2):
        try:
            data = parse_json_block(msgs[-1].get("content", ""))
            items = normalise_checklist(data)
            dl = data.get("deliverables", []) if isinstance(data, dict) else []
            return [str(d) for d in dl if isinstance(d, str) and d.strip()], items, tokens, cost
        except ValueError as e:
            if attempt:
                break
            msgs.append({"role": "user", "content": f"That was not usable ({e}). Return ONLY the JSON object."})
            r = client.chat(TESTER_REMOTE_SYSTEM, msgs, [], effort=effort)
            tokens, cost = tokens + r.tokens_in + r.tokens_out, cost + client.cost(r)
            msgs.append(r.assistant_message())
    raise LLMError("Tester did not return a usable checklist")


def make_plan(client: LLMClient, spec_text: str, checklist: list[dict],
              effort: str = "high") -> tuple[str, int, float]:
    brief = "\n".join(f"- {c['id']} ({'hard' if c['hard'] else 'soft'}): {c['text']}" for c in checklist)
    r = client.chat(PLANNER_SYSTEM, [{"role": "user", "content":
                    f"SPECIFICATION\n\n{spec_text}\n\nCHECKLIST\n{brief}"}], [], effort=effort)
    return r.text.strip(), r.tokens_in + r.tokens_out, client.cost(r)


# ------------------------------------------------------------------ verifiers -> checks
def run_verifier(script: Path, workdir: Path, params_path: Path, timeout: int,
                 results_path: Path | None = None) -> CheckResult:
    root = str(Path(__file__).resolve().parents[1])     # repo root, so verifiers can `import ple_harness.engines`
    env = {**os.environ, "PLE_PARAMS": str(params_path), "PLE_ROOT": str(workdir), "PLE_HARNESS_ROOT": root}
    if results_path is not None:     # the numbers under test: {quantity: {"value", "unit"}} of one division
        env["PLE_RESULTS"] = str(results_path)
    try:
        p = subprocess.run([sys.executable, str(script)], cwd=workdir, env=env, capture_output=True,
                           text=True, timeout=timeout, errors="replace")
    except subprocess.TimeoutExpired:
        return CheckResult(passed=True, verified=False, detail=f"verifier timed out after {timeout}s")
    lines = [l for l in (p.stdout or "").strip().splitlines() if l.strip()]
    try:
        d = json.loads(lines[-1])
        return CheckResult(passed=bool(d["passed"]),
                           margin=float(d["margin"]) if d.get("margin") is not None else None,
                           detail=str(d.get("detail", ""))[:300])
    except (IndexError, ValueError, KeyError, TypeError):
        tail = ((p.stderr or "").strip().splitlines() or ["no output"])[-1][:200]
        return CheckResult(passed=True, verified=False, detail=f"verifier crashed or gave no verdict: {tail}")


def _make_check(item: dict, script: Path | None, params_path: Path, timeout: int):
    def fn(ctx: CheckContext) -> CheckResult:
        if script is None:
            return CheckResult(passed=True, verified=False, detail=item["text"])
        r = run_verifier(script, ctx.workdir, params_path, timeout)
        if not r.verified:   # keep the constraint text so the Auditor knows what to judge
            r.detail = f"{item['text']} [{r.detail}]"
        return r
    return fn


def register_checklist(registry: Registry, items: list[dict], state_dir: Path, params_path: Path,
                       timeout: int = 60) -> None:
    vdir = state_dir / "verifiers"
    vdir.mkdir(parents=True, exist_ok=True)
    for it in items:
        script = None
        if it["verifier"]:
            script = vdir / f"{it['id']}.py"
            script.write_text(it["verifier"])
        registry.add(it["id"], _make_check(it, script, params_path, timeout), hard=it["hard"])
