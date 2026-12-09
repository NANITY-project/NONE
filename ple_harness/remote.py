"""Talking to the task container (docs/protocol.md) from the harness's synchronous code.

The harness runs in the serve container; the task's files live in a separate task container reachable only
through the evaluator's WebSocket (exec / read_file / write_file / http). `Remote` wraps an async
`taskbridge.Session` so the (synchronous) controller, Writer and Tester can run in a worker thread.

  Remote         sync facade: exec, read, write, usage, log, MCP
  RemoteToolbox  the model's tools, acting in the task container (+ MCP search/describe/call)
  Mirror         copies deliverables from the task container into a local directory, so the deterministic
                 checks (linters, verifiers, manifest) run locally on exactly what will be graded
"""
from __future__ import annotations

import asyncio
import json
import shlex
from pathlib import Path
from typing import Any

from .engines.tools import ENGINE_TOOL_NAMES, EngineTools
from .params import ParamStore
from .tools import arg_error

REMOTE_PARAMS = "/tmp/ple_params.json"
MAX_RESULT_CHARS = 20_000
SMALL_FILE = 256 * 1024


def clip(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n[... {len(text) - limit} characters cut ...]\n{text[-half:]}"


class Remote:
    """Synchronous facade over a taskbridge.Session. Call from a worker thread, never from the event loop."""

    def __init__(self, session: Any, loop: asyncio.AbstractEventLoop, fatal: tuple = (), mcp_client_cls: Any = None):
        self.session, self.loop = session, loop
        self.fatal = fatal                       # exceptions (e.g. Cancelled) that must end the run
        self._mcp_cls = mcp_client_cls
        self._mcp: dict[str, Any] = {}           # server name -> MCPClient
        self._mcp_tools: dict[str, tuple[str, dict]] | None = None   # "server/tool" -> (server, tool def)

    # ------------------------------------------------------------------ basics
    @property
    def instruction(self) -> str:
        return self.session.instruction

    @property
    def workdir(self) -> str:
        return self.session.workdir

    def _run(self, coro: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result()

    def time_left(self) -> float | None:
        return self.session.time_left()

    def set_final(self, text: str) -> None:
        """Fallback final message if the task is cancelled or the harness fails."""
        if text:
            self.session.final_message = text

    def log(self, text: str) -> None:
        try:
            self._run(self.session.log(text))
        except self.fatal:
            raise
        except Exception:
            pass

    def usage(self, model: str, tokens_in: int, tokens_out: int, cached: int = 0) -> None:
        try:
            self._run(self.session.usage(model, tokens_in, tokens_out, cached))
        except self.fatal:
            raise
        except Exception:
            pass

    def abspath(self, path: str) -> str:
        return path if path.startswith("/") else f"{self.workdir.rstrip('/')}/{path}"

    # ------------------------------------------------------------------ task container
    def exec(self, command: str, timeout: int = 120) -> tuple[int, str, bool]:
        r = self._run(self.session.exec(command, timeout_sec=timeout))
        return int(r.get("exit_code", -1)), str(r.get("output", "")), bool(r.get("timed_out"))

    def read(self, path: str) -> bytes:
        return self._run(self.session.read_file(self.abspath(path)))

    def write(self, path: str, data: bytes | str) -> int:
        return self._run(self.session.write_file(self.abspath(path), data))

    # ------------------------------------------------------------------ MCP (task applications)
    def _ensure_mcp(self) -> dict[str, tuple[str, dict]]:
        if self._mcp_tools is not None:
            return self._mcp_tools
        tools: dict[str, tuple[str, dict]] = {}
        for srv in self.session.mcp_servers:
            name = str(srv.get("name") or "mcp")
            try:
                client = self._mcp_cls(self.session, srv["url"])
                self._run(client.initialize())
                self._mcp[name] = client
                for t in self._run(client.list_tools()):
                    tools[f"{name}/{t['name']}"] = (name, t)
            except self.fatal:
                raise
            except Exception as e:
                self.log(f"MCP server {name} unavailable: {e!r}"[:300])
        self._mcp_tools = tools
        return tools

    def mcp_search(self, query: str, limit: int = 15) -> str:
        tools = self._ensure_mcp()
        words = [w for w in query.lower().split() if w]
        scored = []
        for key, (_, t) in tools.items():
            hay = f"{key} {t['description']}".lower()
            score = sum(hay.count(w) for w in words) if words else 1
            if score:
                scored.append((score, key, t["description"]))
        scored.sort(key=lambda x: (-x[0], x[1]))
        if not scored:
            return f"no tools match {query!r} ({len(tools)} tools available; try other words)"
        lines = [f"{key}: {desc.strip().splitlines()[0][:140] if desc.strip() else ''}" for _, key, desc in scored[:limit]]
        return f"{len(scored)} matches ({len(tools)} tools total), showing {len(lines)}:\n" + "\n".join(lines)

    def mcp_describe(self, tool: str) -> str:
        tools = self._ensure_mcp()
        if tool not in tools:
            return f"error: no tool {tool!r}; use mcp_search"
        t = tools[tool][1]
        return clip(f"{tool}\n{t['description']}\ninput schema: {json.dumps(t['inputSchema'])}", 6000)

    def mcp_call(self, tool: str, arguments: dict) -> str:
        tools = self._ensure_mcp()
        if tool not in tools:
            return f"error: no tool {tool!r}; use mcp_search"
        server, t = tools[tool]
        res = self._run(self._mcp[server].call_tool(t["name"], arguments))
        parts = []
        for block in res.get("content", []) if isinstance(res, dict) else []:
            parts.append(block.get("text", "") if block.get("type") == "text" else f"[{block.get('type', 'data')} omitted]")
        if isinstance(res, dict) and res.get("isError"):
            parts.insert(0, "(tool reported an error)")
        return clip("\n".join(parts) or json.dumps(res)[:2000])

    @property
    def has_mcp(self) -> bool:
        return bool(self.session.mcp_servers)


# ---------------------------------------------------------------------------------------- tools
def _spec(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required}}


BASE_SPECS = [
    _spec("bash", "Run a bash command in the task container (fresh shell each call: cd and exports do not persist). "
          "Returns the exit code and combined output.",
          {"command": {"type": "string"}, "timeout_sec": {"type": "integer", "description": "default 120, max 600"}},
          ["command"]),
    _spec("read_file", "Read a text file from the task container (optionally a 1-based inclusive line range).",
          {"path": {"type": "string"}, "start": {"type": "integer"}, "end": {"type": "integer"}}, ["path"]),
    _spec("write_file", "Create or overwrite a file in the task container; parent folders are created.",
          {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
    _spec("set_param", "Set a design number in params.json (single source of truth, also visible to your scripts via "
          "$PLE_PARAMS). Dotted names, value as JSON text, e.g. \"2.5\" or \"[1,2]\".",
          {"name": {"type": "string"}, "value_json": {"type": "string"}}, ["name", "value_json"]),
]
MCP_SPECS = [
    _spec("mcp_search", "The task serves project applications (documents, spreadsheets, email, CAD) as tools. "
          "Search them by keywords; returns tool names with one-line descriptions.",
          {"query": {"type": "string"}}, ["query"]),
    _spec("mcp_describe", "Show one application tool's full description and input schema.",
          {"tool": {"type": "string"}}, ["tool"]),
    _spec("mcp_call", "Call one application tool (name from mcp_search) with arguments as a JSON object text.",
          {"tool": {"type": "string"}, "arguments_json": {"type": "string"}}, ["tool", "arguments_json"]),
]
READONLY = {"bash", "read_file", "mcp_search", "mcp_describe", "mcp_call"} | ENGINE_TOOL_NAMES


class RemoteToolbox:
    """Same interface as tools.Toolbox (specs / run), but everything acts in the task container."""

    def __init__(self, remote: Remote, params: ParamStore | None = None, read_only: bool = False,
                 engines: bool = True):
        """engines=False gives a toolbox with no calculators at all (the RAW division works without them)."""
        self.remote, self.params, self.read_only, self.use_engines = remote, params, read_only, engines
        self.engines = EngineTools(fetch=self._fetch_local)
        self._n_fetched = 0

    def specs(self) -> list[dict]:
        base = [s for s in BASE_SPECS if self.params is not None or s["name"] != "set_param"]
        specs = base + (MCP_SPECS if self.remote.has_mcp else []) + (self.engines.specs() if self.use_engines else [])
        return [s for s in specs if s["name"] in READONLY] if self.read_only else specs

    def _fetch_local(self, path: str) -> Path:
        """Copy a file from the task container so an engine (running here) can open it."""
        data = self.remote.read(path)             # always re-read: the Writer may have regenerated the file
        if not data:
            raise FileNotFoundError(path)
        self._n_fetched += 1
        dest = self.engines.make_tmp() / f"f{self._n_fetched}{Path(path).suffix or '.bin'}"
        dest.write_bytes(data)
        return dest

    # ------------------------------------------------------------------ params live in both places
    def init_params(self) -> None:
        if self.params is None:
            return
        try:
            self.remote.write(REMOTE_PARAMS, json.dumps(self.params.all(), indent=2, sort_keys=True))
        except self.remote.fatal:
            raise
        except Exception as e:   # e.g. /tmp not writable in the task container: set_param then reports the error
            self.remote.log(f"could not create {REMOTE_PARAMS}: {e}"[:300])

    def _pull_params(self) -> str:
        if self.params is None:
            return ""
        try:
            text = self.remote.read(REMOTE_PARAMS).decode("utf-8")
            if json.loads(text) != self.params.all():
                self.params.path.write_text(text)
                if not self.params.reload():
                    return "\nWARNING: params.json is not valid JSON; fix it."
        except self.remote.fatal:
            raise
        except Exception:
            return "\nWARNING: params.json is missing or not valid JSON; fix it."
        return ""

    # ------------------------------------------------------------------ dispatch
    def run(self, name: str, args: dict) -> str:
        allowed = {s["name"] for s in self.specs()}
        if name not in allowed:
            return f"ERROR: unknown tool {name!r}"
        try:
            if name in ENGINE_TOOL_NAMES:
                return self.engines.run(name, args)
            fn = {"bash": self._bash, "read_file": self._read, "write_file": self._write,
                  "set_param": self._set_param, "mcp_search": self._mcp_search,
                  "mcp_describe": self._mcp_describe, "mcp_call": self._mcp_call}[name]
            return fn(**args)
        except self.remote.fatal:
            raise
        except TypeError as e:
            return arg_error(name, self.specs(), args, e)
        except Exception as e:  # tool errors go back to the model, they never crash the run
            return f"ERROR: {type(e).__name__}: {e}"

    # ------------------------------------------------------------------ tools
    def _closest_files(self, path: str, n: int = 5) -> list[str]:
        """Real file paths whose names resemble `path` (a misspelling such as 'Federatd' for 'Federated'). Best effort."""
        import difflib
        try:
            _, out, _ = self.remote.exec(f"find {shlex.quote(self.remote.workdir)} -maxdepth 4 -type f 2>/dev/null | head -3000", 30)
        except self.remote.fatal:
            raise
        except Exception:
            return []
        files = [l.strip() for l in out.splitlines() if l.strip()]
        by_name: dict[str, list[str]] = {}
        for f in files:
            by_name.setdefault(Path(f).name.lower(), []).append(f)
        want = Path(path).name.lower()
        close = difflib.get_close_matches(want, list(by_name), n=n, cutoff=0.6)
        return [f for name in close for f in by_name[name]][:n]
    def _bash(self, command: str, timeout_sec: int = 120) -> str:
        timeout = max(1, min(int(timeout_sec or 120), 600))
        code, out, timed_out = self.remote.exec(f"export PLE_PARAMS={REMOTE_PARAMS}; {command}", timeout)
        tail = self._pull_params() if "params" in command else ""
        return clip(f"exit code {code}{' (timed out)' if timed_out else ''}\n{out}") + tail

    def _read(self, path: str, start: int | None = None, end: int | None = None) -> str:
        try:
            raw = self.remote.read(path)
        except self.remote.fatal:
            raise
        except Exception as e:
            near = self._closest_files(path)
            if not near:
                raise
            return f"ERROR: {type(e).__name__}: {e}\nNo such file. Files with a similar name: " + ", ".join(near)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return f"[binary file, {len(raw)} bytes]"
        if start or end:
            text = "\n".join(text.splitlines()[max((start or 1) - 1, 0):end])
        return clip(text)

    def _write(self, path: str, content: str) -> str:
        size = self.remote.write(path, content)
        tail = self._pull_params() if self.remote.abspath(path) == REMOTE_PARAMS else ""
        return f"wrote {size} bytes to {path}" + tail

    def _set_param(self, name: str, value_json: str) -> str:
        if self.params is None:
            return "ERROR: params are not enabled"
        try:
            value = json.loads(value_json)
        except json.JSONDecodeError:
            value = value_json
        changed = self.params.set(name, value)
        self.remote.write(REMOTE_PARAMS, json.dumps(self.params.all(), indent=2, sort_keys=True))
        return f"{name} = {json.dumps(value)} ({'changed' if changed else 'unchanged'})"

    def _mcp_search(self, query: str) -> str:
        return self.remote.mcp_search(query)

    def _mcp_describe(self, tool: str) -> str:
        return self.remote.mcp_describe(tool)

    def _mcp_call(self, tool: str, arguments_json: str) -> str:
        try:
            args = json.loads(arguments_json or "{}")
            if not isinstance(args, dict):
                raise ValueError("not a JSON object")
        except ValueError as e:
            return f"error: arguments_json must be a JSON object ({e})"
        return self.remote.mcp_call(tool, args)


# ---------------------------------------------------------------------------------------- mirror
class Mirror:
    """Local copy of the deliverables. Remote /app/out/r.xlsx lives at <root>/app/out/r.xlsx."""

    def __init__(self, remote: Remote, root: Path):
        self.remote, self.root = remote, Path(root)
        self.cache: dict[str, tuple[str, str]] = {}      # remote path -> (size, mtime in ns) last copied
        self.errors: dict[str, str] = {}

    @staticmethod
    def local_rel(remote_path: str) -> str:
        return remote_path.lstrip("/")

    def pull(self, paths: list[str]) -> None:
        """Copy changed deliverables down, delete local copies of files that no longer exist."""
        if not paths:
            return
        paths = [self.remote.abspath(p) for p in paths]
        quoted = " ".join(shlex.quote(p) for p in paths)
        _, out, _ = self.remote.exec(f"stat -c '%s|%y|%n' -- {quoted} 2>/dev/null", 60)
        present: dict[str, tuple[str, str]] = {}
        for line in out.splitlines():
            parts = line.split("|", 2)
            if len(parts) == 3 and parts[2] in paths:
                present[parts[2]] = (parts[0], parts[1])
        for p in paths:
            dst = self.root / self.local_rel(p)
            if p not in present:
                dst.unlink(missing_ok=True)
                self.cache.pop(p, None)
                continue
            size = int(present[p][0]) if present[p][0].isdigit() else 0
            # Big files: skip the copy when size and nanosecond mtime are unchanged. Small files are always
            # re-read: a same-size rewrite within one timestamp tick must never leave the checks on a stale copy.
            if size > SMALL_FILE and self.cache.get(p) == present[p] and dst.exists():
                continue
            try:
                data = self.remote.read(p)
            except self.remote.fatal:
                raise
            except Exception as e:                     # directory, over 10 MB, unreadable: skip, keep going
                self.errors[p] = str(e)[:200]
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
            self.cache[p] = present[p]
            self.errors.pop(p, None)

    def push(self, paths: list[str]) -> None:
        """Write local copies back to the task container (used when the best snapshot is restored)."""
        for p in paths:
            src = self.root / self.local_rel(self.remote.abspath(p))
            if src.exists():
                self.remote.write(p, src.read_bytes())
