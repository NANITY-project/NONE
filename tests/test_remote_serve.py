"""The remote layer and serve.py, exercised over a real WebSocket against a fake evaluator that plays the
task container (docs/protocol.md). The model is scripted; no network, no Docker."""
import asyncio
import base64
import json
import socket
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

pytest.importorskip("websockets")
from websockets.asyncio.client import connect

import serve
import taskbridge
from ple_harness.llm import LLMResponse, ToolCall
from ple_harness.params import ParamStore
from ple_harness.remote import REMOTE_PARAMS, Mirror, Remote, RemoteToolbox


def R(text="", calls=(), tin=100):
    return LLMResponse(text=text, tool_calls=[ToolCall(f"id{i}", n, a) for i, (n, a) in enumerate(calls)],
                       tokens_in=tin, tokens_out=10)


class ScriptedClient:
    """Dispatches on the system prompt; Tester/Auditor answers are fixed, Writer turns come from a script."""
    def __init__(self, tester, writer, audit=None):
        self.tester, self.writer, self.audit = list(tester), list(writer), audit
        self.on_usage = None
        self.systems: list[str] = []

    def cost(self, r):
        return 0.0

    def chat(self, system, messages, tools=None, effort="medium", **kw):
        self.systems.append(system[:24])
        if system.startswith("You are the Tester"):
            r = self.tester.pop(0)
        elif system.startswith("You are the Planner"):
            r = R("1. write the report")
        elif system.startswith("You are the Auditor"):
            r = R(json.dumps(self.audit or {"passed": True, "issues": []}))
        else:
            r = self.writer.pop(0)
        if self.on_usage:
            self.on_usage("fake", r.tokens_in, r.tokens_out, 0)
        return r


# ------------------------------------------------------------------ fake task container behind a websocket
async def evaluator(port, instruction, workdir, mcp_servers=()):
    seen = {"usage": 0, "done": None, "error": None}
    for _ in range(50):
        try:
            ws = await connect(f"ws://127.0.0.1:{port}", max_size=16 << 20)
            break
        except OSError:
            await asyncio.sleep(0.1)
    async with ws:
        await ws.send(json.dumps({"type": "task", "protocol": 1, "session": "s", "instruction": instruction,
                                  "workdir": workdir, "mcp_servers": list(mcp_servers),
                                  "limits": {"agent_timeout_sec": 3600, "exec_timeout_sec": 600,
                                             "max_output_bytes": 100000, "max_write_bytes": 10000000}}))
        async for raw in ws:
            m = json.loads(raw)
            t = m["type"]
            if t == "exec":
                p = await asyncio.to_thread(subprocess.run, ["bash", "-c", m["command"]], cwd=workdir,
                                            capture_output=True, text=True, timeout=m.get("timeout_sec") or 120)
                reply = {"ok": True, "exit_code": p.returncode, "output": p.stdout + p.stderr,
                         "truncated": False, "timed_out": False}
            elif t == "read_file":
                try:
                    data = Path(m["path"]).read_bytes()
                    reply = {"ok": True, "content_b64": base64.b64encode(data).decode(), "size": len(data),
                             "truncated": False}
                except OSError as e:
                    reply = {"ok": False, "error": str(e)}
            elif t == "write_file":
                p = Path(m["path"])
                p.parent.mkdir(parents=True, exist_ok=True)
                with p.open("ab" if m.get("append") else "wb") as f:
                    f.write(base64.b64decode(m["content_b64"]))
                reply = {"ok": True, "size": p.stat().st_size}
            elif t == "usage":
                seen["usage"] += 1
                continue
            elif t == "log":
                continue
            elif t == "done":
                seen["done"] = m["final_message"]
                break
            elif t == "error":
                seen["error"] = m["message"]
                break
            else:
                continue
            await ws.send(json.dumps({"type": "result", "id": m["id"], **reply}))
    return seen


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def run_session(instruction, workdir):
    port = free_port()
    server = asyncio.create_task(taskbridge.serve_forever(serve.solve, port))
    try:
        return await asyncio.wait_for(evaluator(port, instruction, workdir), 60)
    finally:
        server.cancel()


VERIFIER = ("import json, os\n"
            "p = json.load(open(os.environ['PLE_PARAMS']))\n"
            "t = open(os.path.join(os.environ['PLE_ROOT'], '{rel}')).read()\n"
            "print(json.dumps({{'passed': str(p['beam']['length']) in t, 'margin': None, 'detail': t}}))")


def test_serve_end_to_end_over_websocket(tmp_path, monkeypatch):
    work = tmp_path / "container_app"
    work.mkdir()
    report = work / "out" / "report.txt"
    (work / "brief.txt").write_text("Beam length must be 2.5 m. Put the result in out/report.txt")
    rel = str(report).lstrip("/")
    checklist = {"deliverables": [str(report), str(work / "outdir") + "/", str(work)], "items": [
        {"id": "C1", "text": "length is 2.5 m", "hard": True, "verifier": VERIFIER.format(rel=rel)},
        {"id": "C2", "text": "report is tidy", "hard": False, "verifier": None}]}
    client = ScriptedClient(
        tester=[R(calls=[("bash", {"command": "cat brief.txt"})]), R(json.dumps(checklist))],
        writer=[R(calls=[("write_file", {"path": str(report), "content": "length=1.0"}),
                         ("set_param", {"name": "beam.length", "value_json": "2.5"})]), R("draft done"),
                R(calls=[("write_file", {"path": str(report), "content": "length=2.5"})]), R("Report written.")])
    monkeypatch.setenv("MODEL_NAME", "fake")
    monkeypatch.setattr(serve, "make_client", lambda cfg, remote: (setattr(client, "on_usage", remote.usage), client)[1])

    seen = asyncio.run(run_session("Do the beam task. Read brief.txt.", str(work)))

    assert seen["error"] is None and seen["done"], seen
    assert "Deliverables: " + str(report) in seen["done"] and str(work / "outdir") + "/" in seen["done"] and "Report written." in seen["done"]
    assert "stop reason: clean" in seen["done"] and "Open hard-constraint" not in seen["done"]
    assert report.read_text() == "length=2.5"                      # the fix landed in the task container
    assert json.loads(Path(REMOTE_PARAMS).read_text())["beam"]["length"] == 2.5
    assert seen["usage"] >= 5                                      # usage reported to the evaluator per model call
    assert sum(s.startswith("You are the Auditor") for s in client.systems) == 1   # C2 was unverified


def test_serve_survives_tester_failure(tmp_path, monkeypatch):
    work = tmp_path / "c"
    work.mkdir()
    from ple_harness import entry
    monkeypatch.setattr(entry, "TESTER_BACKOFF", (0, 0))     # retries are real; do not wait in a test
    client = ScriptedClient(tester=[R("no json")] * 12, writer=[R("Nothing to check; done.")])
    monkeypatch.setenv("MODEL_NAME", "fake")
    monkeypatch.setattr(serve, "make_client", lambda cfg, remote: client)
    seen = asyncio.run(run_session("Some task", str(work)))
    assert seen["error"] is None and "Nothing to check; done." in seen["done"]
    assert "NOT VERIFIED" in seen["done"] and "stop reason: clean" not in seen["done"]


# ------------------------------------------------------------------ unit: remote pieces
class FakeSession:
    """Async stand-in for taskbridge.Session backed by a real directory."""
    def __init__(self, workdir, mcp=False):
        self.instruction, self.workdir, self.final_message = "task", str(workdir), ""
        self.mcp_servers = [{"name": "apps", "url": "http://x/mcp/"}] if mcp else []

    def time_left(self):
        return 3600.0

    async def exec(self, command, timeout_sec=120):
        p = subprocess.run(["bash", "-c", command], cwd=self.workdir, capture_output=True, text=True)
        return {"exit_code": p.returncode, "output": p.stdout + p.stderr, "timed_out": False}

    async def read_file(self, path):
        try:
            return Path(path).read_bytes()
        except OSError as e:
            raise taskbridge.TaskError(str(e))

    async def write_file(self, path, data, append=False):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data.encode() if isinstance(data, str) else data)
        return p.stat().st_size

    async def log(self, text):
        pass

    async def usage(self, *a):
        pass


class FakeMCP:
    def __init__(self, session, url):
        pass

    async def initialize(self):
        return {}

    async def list_tools(self):
        return [{"name": "read_pdf", "description": "Extract text from a PDF document", "inputSchema": {"type": "object"}},
                {"name": "send_email", "description": "Send an email", "inputSchema": {}}]

    async def call_tool(self, name, arguments):
        return {"content": [{"type": "text", "text": f"{name}:{arguments}"}, {"type": "image"}], "isError": False}


@pytest.fixture
def remote_env(tmp_path):
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    def make(mcp=False):
        work = tmp_path / "task"
        work.mkdir(exist_ok=True)
        return Remote(FakeSession(work, mcp), loop, fatal=(taskbridge.Cancelled,), mcp_client_cls=FakeMCP), work

    yield make
    loop.call_soon_threadsafe(loop.stop)


def test_mirror_pull_push_and_deletes(remote_env, tmp_path):
    remote, work = remote_env()
    (work / "a.txt").write_text("one")
    mirror = Mirror(remote, tmp_path / "mirror")
    paths = [str(work / "a.txt"), str(work / "missing.txt"), "rel.txt"]
    (work / "rel.txt").write_text("r")
    mirror.pull(paths)
    assert (mirror.root / str(work / "a.txt").lstrip("/")).read_text() == "one"
    assert (mirror.root / (str(work) + "/rel.txt").lstrip("/")).exists()          # relative path resolved to workdir
    assert not (mirror.root / str(work / "missing.txt").lstrip("/")).exists()
    (work / "a.txt").write_text("two!")
    mirror.pull(paths)
    assert (mirror.root / str(work / "a.txt").lstrip("/")).read_text() == "two!"
    (work / "a.txt").unlink()
    mirror.pull(paths)
    assert not (mirror.root / str(work / "a.txt").lstrip("/")).exists()
    (mirror.root / str(work / "rel.txt").lstrip("/")).parent.mkdir(parents=True, exist_ok=True)
    local = mirror.root / (str(work) + "/rel.txt").lstrip("/")
    local.write_text("restored")
    mirror.push(["rel.txt"])
    assert (work / "rel.txt").read_text() == "restored"


def test_mirror_same_size_rewrite_is_not_stale(remote_env, tmp_path):
    remote, work = remote_env()
    mirror = Mirror(remote, tmp_path / "m")
    f = work / "r.txt"
    for text in ("aaaa", "bbbb", "cccc"):          # same size, written back to back
        f.write_text(text)
        mirror.pull([str(f)])
        assert (mirror.root / str(f).lstrip("/")).read_text() == text


def test_remote_toolbox_tools_and_param_sync(remote_env, tmp_path):
    remote, work = remote_env()
    ps = ParamStore(tmp_path / "params.json")
    tb = RemoteToolbox(remote, ps)
    tb.init_params()
    assert "changed" in tb.run("set_param", {"name": "a.b", "value_json": "3"})
    assert json.loads(Path(REMOTE_PARAMS).read_text())["a"]["b"] == 3
    # a script in the task container edits the shared params file; the harness sees it
    out = tb.run("bash", {"command": f"python3 - <<'E'\nimport json,os\np=os.environ['PLE_PARAMS']\nd=json.load(open(p))\nd['a']['b']=7\njson.dump(d,open(p,'w'))\nE\necho params done"})
    assert out.startswith("exit code 0") and ps.get("a.b") == 7
    assert "bytes" in tb.run("write_file", {"path": "x/y.txt", "content": "hello"})
    assert tb.run("read_file", {"path": "x/y.txt"}) == "hello"
    assert tb.run("read_file", {"path": "x/y.txt", "start": 1, "end": 1}) == "hello"
    assert tb.run("read_file", {"path": "nope"}).startswith("ERROR")
    assert "unknown tool" in tb.run("mcp_search", {"query": "pdf"})            # no MCP servers: tool not offered
    ro = RemoteToolbox(remote, None, read_only=True)
    from ple_harness.engines.tools import ENGINE_TOOL_NAMES, enabled
    assert {s["name"] for s in ro.specs()} == {"bash", "read_file"} | (ENGINE_TOOL_NAMES if enabled() else set())   # engines are read-only helpers
    assert "unknown tool" in ro.run("write_file", {"path": "z", "content": "x"})


def test_mcp_tools_search_describe_call(remote_env):
    remote, _ = remote_env(mcp=True)
    tb = RemoteToolbox(remote, None)
    assert {"mcp_search", "mcp_describe", "mcp_call"} <= {s["name"] for s in tb.specs()}
    found = tb.run("mcp_search", {"query": "pdf text"})
    assert "apps/read_pdf" in found and "send_email" not in found
    assert "no tools match" in tb.run("mcp_search", {"query": "zzz"})
    assert "input schema" in tb.run("mcp_describe", {"tool": "apps/read_pdf"})
    called = tb.run("mcp_call", {"tool": "apps/read_pdf", "arguments_json": "{\"path\": \"/a.pdf\"}"})
    assert "read_pdf:{'path': '/a.pdf'}" in called and "[image omitted]" in called
    assert "must be a JSON object" in tb.run("mcp_call", {"tool": "apps/read_pdf", "arguments_json": "[1]"})
    assert "no tool" in tb.run("mcp_call", {"tool": "apps/nope", "arguments_json": "{}"})


def test_cancelled_propagates_through_toolbox(remote_env):
    remote, _ = remote_env()

    async def boom(*a, **k):
        raise taskbridge.Cancelled()

    remote.session.exec = boom
    with pytest.raises(taskbridge.Cancelled):
        RemoteToolbox(remote, None).run("bash", {"command": "ls"})     # must end the run, not become a tool error
