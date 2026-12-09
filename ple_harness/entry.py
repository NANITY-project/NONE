"""Pipeline for a run inside the PLE evaluation (one task per process, files in a separate container).

  Tester explores the project files (read-only)  ->  checklist + verifiers + deliverable paths
  Planner                                        ->  short plan
  controller loop: Writer step (tools act in the task container) -> pull deliverables -> full check suite
                   -> Auditor on unverified items
Nothing here names a task, a discipline or a file: everything comes from the task text and its files.
"""
from __future__ import annotations

import json
import os
import random
import re
import shlex
import sys
import time
from pathlib import Path

from .assumptions import AssumptionStore
from .auditor import LLMAuditor
from .checks import Registry
from .config import Config
from .controller import Controller
from .instructions import WRITER_SYSTEM
from .llm import LLMClient, LLMError
from .params import ParamStore
from .remote import REMOTE_PARAMS, Mirror, Remote, RemoteToolbox
from .stubs import check_no_stubs
from .tester import explore_and_extract, make_plan, register_checklist
from .writer import LLMWriter

WRAP_UP_MARGIN_SEC = 600     # keep this much of the task's time for the final pull and the done message
TESTER_ATTEMPTS = int(os.environ.get("PLE_TESTER_ATTEMPTS", "3"))
TESTER_BACKOFF = (45, 120)   # seconds before attempt 2 and 3 (the LLM layer already waits out short 503 bursts)
OUTPUT_FILE = re.compile(r"[\w][\w\-./]*\.(?:xlsx|xlsm|csv|json|md|txt|pdf|dxf|docx|pptx|zip|py|png|svg|stl|ifc|dwg)\b", re.I)


class RemoteController(Controller):
    """Controller whose deliverables live in the task container: restoring the best snapshot writes it back there."""

    def __init__(self, *args, mirror: Mirror, remote_paths: list[str], **kwargs):
        super().__init__(*args, **kwargs)
        self.mirror, self.remote_paths = mirror, remote_paths

    def restore(self, tag: str) -> None:
        super().restore(tag)
        self.mirror.push(self.remote_paths)


def split_deliverables(remote: Remote, paths: list[str]) -> tuple[list[str], list[str]]:
    """(files, directories). Some tasks deliver a whole folder (a trailing '/', or a folder that already
    exists). Folders are never mirrored or required by the local manifest check: they stay in the task
    container, where they are graded, and are only named in the final message."""
    dirs = {p for p in paths if p.endswith("/")}
    rest = [p for p in paths if p not in dirs]
    if rest:
        cmd = "for p in " + " ".join(shlex.quote(p) for p in rest) + '; do [ -d "$p" ] && printf "%s\\n" "$p"; done; true'
        try:
            dirs |= {line for line in remote.exec(cmd, 30)[1].splitlines() if line in rest}
        except remote.fatal:
            raise
        except Exception:
            pass
    return [p for p in paths if p not in dirs], [p for p in paths if p in dirs]


def _make_trace(remote):
    """DEBUG_TRACE=1: show every model turn and tool result as it happens (container stderr and the evaluator log)."""
    def trace(text: str) -> None:
        print(text, file=sys.stderr, flush=True)
        remote.log(text)
    return trace


def _brief(checklist: list[dict]) -> str:
    return "\n".join(f"- {c['id']} ({'hard' if c['hard'] else 'soft'}): {c['text']}" for c in checklist)


def run_tester(client: LLMClient, toolbox, instruction: str, effort: str, log=lambda m: None,
               attempts: int | None = None, backoff: tuple | None = None, sleep=None,
               time_left=lambda: None):
    """Tester with retries. Returns (deliverables, checklist, tokens, cost) or None when every attempt failed.
    Unusable output (ValueError / LLMError) and an unavailable endpoint are both retried, after a pause."""
    attempts = TESTER_ATTEMPTS if attempts is None else attempts
    backoff = TESTER_BACKOFF if backoff is None else backoff
    sleep = sleep or time.sleep
    for n in range(1, attempts + 1):
        try:
            return explore_and_extract(client, toolbox, instruction, effort)
        except (LLMError, ValueError) as e:
            log(f"Tester attempt {n}/{attempts} failed: {e}"[:500])
            if n == attempts:
                break
            wait = backoff[min(n - 1, len(backoff) - 1)] * random.uniform(0.8, 1.2)
            left = time_left()
            if left is not None and left < wait + WRAP_UP_MARGIN_SEC + 600:
                break               # not enough task time left to wait and still do the work
            sleep(wait)
    return None


def fallback_deliverables(remote: Remote, instruction: str) -> list[str]:
    """Used only when the Tester is gone: file names the task text asks for that do not exist yet
    (inputs already exist, outputs do not). Gives the manifest and stub checks something to guard."""
    names = list(dict.fromkeys(m.group(0) for m in OUTPUT_FILE.finditer(instruction)))
    if not names:
        return []
    cmd = "for p in " + " ".join(shlex.quote(remote.abspath(n)) for n in names) + '; do [ -e "$p" ] || printf "%s\\n" "$p"; done; true'
    try:
        return [l for l in remote.exec(cmd, 30)[1].splitlines() if l.strip()]
    except remote.fatal:
        raise
    except Exception:
        return []


def compose_final(summary: str, rep: dict, deliverables: list[str], checklist: list[dict],
                  degraded: bool = False) -> str:
    """Graders read this next to the files: say what exists, where, and what is still open."""
    text = {c["id"]: c["text"] for c in checklist}
    text["no_stubs"] = "placeholder, filler or stub content found in a deliverable"
    text["manifest"] = "a required deliverable is missing or empty"
    lines = [summary.strip() or "Work finished; see the deliverables."]
    if deliverables:
        lines.append("Deliverables: " + ", ".join(deliverables))
    if rep.get("hard_fail"):
        lines.append("Open hard-constraint failures reported by the harness's own checks: "
                     + "; ".join(f"{n} ({text.get(n, '')[:120]})" for n in rep["hard_fail"]))
    reason = rep.get("stop_reason", "unknown")
    if degraded:     # no checklist was built: "clean" would only mean "no stubs found", never "constraints met"
        lines.append("NOT VERIFIED: the constraint checklist could not be built (model endpoint unavailable), so the "
                     "deliverables were only checked for existence and placeholder/stub content, not against the "
                     "task's constraints." + (" Harness stop reason: unverified." if reason == "clean"
                                              else f" Harness stop reason: {reason}."))
    else:
        lines.append(f"Harness stop reason: {reason}.")
    return "\n\n".join(lines)


def solve_blocking(remote: Remote, cfg: Config, client: LLMClient, root: Path) -> str:
    root = Path(root)
    state = root / ".ple"
    state.mkdir(parents=True, exist_ok=True)
    instruction = remote.instruction
    params = ParamStore(root / "params.json")
    writable = RemoteToolbox(remote, params)
    writable.init_params()
    readonly = RemoteToolbox(remote, None, read_only=True)
    spent_tokens, spent_cost = 0, 0.0

    # Tester: constraints and deliverables from the task and its files only. If it fails, carry on without
    # checks rather than lose the task: the Writer still works and the manifest/linters still run.
    got = run_tester(client, readonly, instruction, cfg.effort_for("extract"), remote.log,
                     time_left=remote.time_left)
    degraded = got is None
    if degraded:
        remote.log("Tester failed after all attempts: continuing WITHOUT a checklist; result will be marked unverified")
        deliverables, checklist = fallback_deliverables(remote, instruction), []
    else:
        deliverables, checklist, t, c = got
        spent_tokens, spent_cost = spent_tokens + t, spent_cost + c
    deliverables = [remote.abspath(d) for d in deliverables]
    files, _dirs = split_deliverables(remote, deliverables)
    (state / "checklist.json").write_text(json.dumps({"deliverables": deliverables, "items": checklist}, indent=2))

    plan_text = ""
    if checklist:
        try:
            plan_text, t, c = make_plan(client, instruction, checklist, cfg.effort_for("plan"))
            spent_tokens, spent_cost = spent_tokens + t, spent_cost + c
        except LLMError as e:
            remote.log(f"Planner failed, continuing without a plan: {e}"[:300])

    cfg.required_files = cfg.deliverables = [Mirror.local_rel(d) for d in files]
    registry = Registry()
    register_checklist(registry, checklist, state, params.path, cfg.verifier_timeout)
    # Placeholder/stub content is always a hard failure, with or without a checklist.
    registry.add("no_stubs", lambda ctx: check_no_stubs(ctx, list(cfg.deliverables)), hard=True)

    left = remote.time_left()
    if left is not None:
        cfg.max_seconds = max(min(cfg.max_seconds, left - WRAP_UP_MARGIN_SEC), 60)

    prefix = (WRITER_SYSTEM
              + f"\n\nENVIRONMENT\nbash starts in {remote.workdir}. Your design numbers live in {REMOTE_PARAMS} "
                f"(also $PLE_PARAMS inside bash).\n\nTASK\n\n{instruction}"
              + (f"\n\nCONSTRAINT CHECKLIST (checked automatically after each step)\n{_brief(checklist)}"
                 if checklist else "")
              + (f"\n\nPLAN\n{plan_text}" if plan_text else ""))   # stable prefix: never edited afterwards

    mirror = Mirror(remote, root)
    writer_box: dict = {}

    def after_step() -> None:
        mirror.pull(files)
        remote.set_final(writer_box["w"].last_text)

    trace = _make_trace(remote) if os.environ.get("DEBUG_TRACE") == "1" else None   # debugging only
    if trace and hasattr(client, "log_hook"):
        client.log_hook = remote.log
    writer = LLMWriter(client, writable, cfg, prefix, post_step=after_step, time_left=remote.time_left,
                       display_files=deliverables, trace=trace)
    writer_box["w"] = writer
    spec = instruction + (f"\n\nCONSTRAINT CHECKLIST\n{_brief(checklist)}" if checklist else "")
    auditor = LLMAuditor(client, root, spec, cfg.deliverables, cfg) if checklist and files else None
    ctrl = RemoteController(root, cfg, params, registry, writer, auditor=auditor,
                            assumptions=AssumptionStore(state / "assumptions.json"),
                            mirror=mirror, remote_paths=files)
    ctrl.budget.add(spent_tokens, spent_cost)
    try:
        rep = ctrl.run("design")
    except LLMError as e:       # model endpoint kept failing; what is already in the container still gets graded
        rep = {"stop_reason": f"model_error: {str(e)[:150]}", "hard_fail": []}
    return compose_final(writer.last_text, rep, deliverables, checklist, degraded)
