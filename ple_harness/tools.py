"""Tools the Writer can call. File tools are confined to the workdir and cannot touch `.ple/`
(the controller's own state: ledger, checklist, verifiers, snapshots).

`bash` is not a sandbox. The evaluation container is the sandbox; do not run this on a machine
you care about with a model you do not trust.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from .engines.tools import ENGINE_TOOL_NAMES, EngineTools
from .params import ParamStore

STATE_DIR = ".ple"


def _spec(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required}}


TOOL_SPECS = [
    _spec("bash", "Run a shell command in the workspace. Returns exit code and combined output.",
          {"command": {"type": "string", "description": "Shell command"}}, ["command"]),
    _spec("read_file", "Read a text file from the workspace (optionally a 1-based inclusive line range).",
          {"path": {"type": "string"}, "start": {"type": "integer"}, "end": {"type": "integer"}}, ["path"]),
    _spec("write_file", "Create or overwrite a file in the workspace.",
          {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
    _spec("set_param", "Set a design number in params.json (single source of truth). Use dotted names, "
          "e.g. beam.length. Pass the value as JSON text, e.g. \"2.5\" or \"[1,2]\" or \"\\\"steel\\\"\".",
          {"name": {"type": "string"}, "value_json": {"type": "string"}}, ["name", "value_json"]),
]


def _clip(text: str, limit: int = 6000) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + f"\n... [{len(text) - limit} chars omitted] ...\n" + text[-half:]


class Toolbox:
    def __init__(self, workdir: str | Path, params: ParamStore, bash_timeout: int = 300):
        self.workdir = Path(workdir).resolve()
        self.params = params
        self.bash_timeout = bash_timeout
        self.engines = EngineTools(fetch=self._safe)

    def specs(self) -> list[dict]:
        return TOOL_SPECS + self.engines.specs()

    # ------------------------------------------------------------------ helpers
    def _safe(self, rel: str) -> Path:
        p = (self.workdir / rel).resolve()
        if p != self.workdir and self.workdir not in p.parents:
            raise ValueError(f"path outside workspace: {rel}")
        if p == self.workdir / STATE_DIR or (self.workdir / STATE_DIR) in p.parents:
            raise ValueError(f"{STATE_DIR}/ is reserved for the harness")
        return p

    def _sync_params(self) -> str:
        return "" if self.params.reload() else "\nWARNING: params.json is not valid JSON; fix it."

    # ------------------------------------------------------------------ dispatch
    def run(self, name: str, args: dict) -> str:
        if isinstance(args, dict) and "_raw" in args:   # llm.py could not parse the arguments (usually truncated)
            return ("ERROR: your tool call was cut off or was not valid JSON (output limit). "
                    "Retry with a much shorter call; write big files in several smaller pieces.")
        try:
            if name in ENGINE_TOOL_NAMES:
                return self.engines.run(name, args)
            fn = {"bash": self._bash, "read_file": self._read, "write_file": self._write,
                  "set_param": self._set_param}.get(name)
            if fn is None:
                return f"ERROR: unknown tool {name!r}"
            return fn(**args)
        except TypeError as e:
            return f"ERROR: bad arguments for {name}: {e}"
        except Exception as e:  # tool errors go back to the model, they never crash the run
            return f"ERROR: {e}"

    # ------------------------------------------------------------------ tools
    def _bash(self, command: str) -> str:
        env = {**os.environ, "PLE_PARAMS": str(self.params.path)}
        try:
            p = subprocess.run(["bash", "-c", command], cwd=self.workdir, env=env, capture_output=True,
                               text=True, timeout=self.bash_timeout, errors="replace")
            out, code = (p.stdout or "") + (p.stderr or ""), p.returncode
        except subprocess.TimeoutExpired as e:
            partial = (e.stdout or b"")
            partial = partial.decode("utf-8", "replace") if isinstance(partial, bytes) else partial
            return f"[timed out after {self.bash_timeout}s]\n{_clip(partial)}"
        return f"exit {code}\n{_clip(out)}" + self._sync_params()

    def _read(self, path: str, start: int | None = None, end: int | None = None) -> str:
        p = self._safe(path)
        if not p.exists():
            return f"ERROR: {path} does not exist"
        raw = p.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return f"[binary file, {len(raw)} bytes]"
        if start or end:
            lines = text.splitlines()
            text = "\n".join(lines[max((start or 1) - 1, 0):end])
        return _clip(text, 20000)

    def _write(self, path: str, content: str) -> str:
        p = self._safe(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        return f"wrote {path} ({len(content)} chars)" + self._sync_params()

    def _set_param(self, name: str, value_json: str) -> str:
        try:
            value = json.loads(value_json)
        except json.JSONDecodeError:
            value = value_json   # bare words are taken as strings
        changed = self.params.set(name, value)
        return f"{name} = {json.dumps(value)} ({'changed' if changed else 'unchanged'})"
