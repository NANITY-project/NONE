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


ROLES = (("You are the Planner", "plan"), ("You are the engine division, last step", "checklist"),
         ("You are the engine division", "engine"), ("You are the RAW division, repairing", "repair"),
         ("You are the RAW division", "raw"))


class ScriptedClient:
    """Answers by role (the system prompt decides): plan, engine, checklist, raw, repair. Records every call."""
    def __init__(self, **scripts):
        self.scripts = {k: list(v) for k, v in scripts.items()}
        self.on_usage = None
        self.calls: list[dict] = []

    def cost(self, r):
        return 0.0

    def chat(self, system, messages, tools=None, effort="medium", **kw):
        role = next(r for prefix, r in ROLES if system.startswith(prefix))
        self.calls.append({"role": role, "first": messages[0]["content"], "n": len(messages),
                           "tools": {t["name"] for t in tools or []}})
        r = self.scripts[role].pop(0) if self.scripts.get(role) else R("{}")
        if self.on_usage:
            self.on_usage("fake", r.tokens_in, r.tokens_out, 0)
        return r

    def roles(self):
        return [c["role"] for c in self.calls]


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
            "d = json.load(open(os.environ['PLE_RESULTS']))\n"
            "v = d['beam length']['value']\n"
            "print(json.dumps({'passed': abs(v - 2.5) < 0.01, 'margin': None, 'detail': 'beam length is %s' % v}))")


def tables(inputs=(), results=(), note="n", **extra):
    return json.dumps({"inputs": list(inputs), "results": list(results), "note": note, **extra})


def length_row(v, **kw):
    return {"quantity": "beam length", "value": v, "unit": "m", **kw}


def test_full_pipeline_over_websocket_engine_first_raw_blind_then_one_repair(tmp_path, monkeypatch):
    work = tmp_path / "container_app"
    work.mkdir()
    report = work / "out" / "report.txt"
    brief = work / "brief.txt"
    brief.write_text("Beam length must be 2.5 m. Put the result in out/report.txt")
    src = {"source_file": str(brief), "location": "line 1"}
    plan = {"requirements": ["report states the beam length"], "input_files": [{"path": str(brief), "holds": "the brief"}],
            "deliverables": [str(report), str(work / "outdir") + "/"], "steps": ["Read the length and write the report."]}
    client = ScriptedClient(
        plan=[R(calls=[("bash", {"command": "cat brief.txt"})]), R(json.dumps(plan))],
        engine=[R(calls=[("bash", {"command": "cat brief.txt"})]),
                R(tables([length_row(2.5, **src)], [length_row(2.5, basis="hand: read from the brief")]))],
        checklist=[R(json.dumps({"items": [{"id": "C1", "text": "length is 2.5 m", "hard": True, "verifier": VERIFIER,
                                            "quantities": ["beam length"]}]}))],
        raw=[R(calls=[("write_file", {"path": str(report), "content": "length=1.0"})]),
             R(tables([length_row(2.5, **src)], [length_row(1.0, basis="hand")], note="Report drafted."))],
        repair=[R(calls=[("write_file", {"path": str(report), "content": "length=2.5"})]),
                R(tables([length_row(2.5, **src)], [length_row(2.5, basis="hand")],
                         decisions=[{"quantity": "beam length", "wrong_side": "raw", "reason": "brief line 1 says 2.5 m"}]))])
    monkeypatch.setenv("MODEL_NAME", "fake")
    monkeypatch.setenv("PLE_MODE", "full")
    monkeypatch.setattr(serve, "make_client", lambda cfg, remote: (setattr(client, "on_usage", remote.usage), client)[1])

    seen = asyncio.run(run_session("Do the beam task. Read brief.txt.", str(work)))

    done = seen["done"]
    assert seen["error"] is None and done, seen
    assert report.read_text() == "length=2.5"                                   # the repair landed in the task container
    assert "Deliverables: " + str(report) in done and str(work / "outdir") + "/" in done
    assert "Cross-check found" in done and "RAW repaired once" in done and "RAW wrong 1" in done
    assert "Open findings" not in done and "Unverified" not in done            # verifier C1 covers the one delivered number
    # order: plan, then the whole engine division, then RAW, then one repair
    roles = client.roles()
    assert roles == ["plan"] * 2 + ["engine"] * 2 + ["checklist", "raw", "raw", "repair", "repair"]
    by = {r: [c for c in client.calls if c["role"] == r] for r in set(roles)}
    for role in ("engine", "raw", "repair"):
        assert by[role][0]["n"] == 1                                            # every step starts with a fresh history
    raw_first = by["raw"][0]["first"]
    assert "Beam length must be 2.5" not in raw_first and "beam length = 2.5" not in raw_first   # RAW is blind to the engine
    assert "KNOWN FAILURE MODES" not in raw_first or "[G-" in raw_first
    assert "THE ENGINE DIVISION'S TABLES" in by["repair"][0]["first"] and "GRADING OF BOTH" in by["repair"][0]["first"]
    assert "check C1" in by["repair"][0]["first"] and "FAIL" in by["repair"][0]["first"]      # RAW's wrong answer was graded
    assert not any(n.startswith("engine_") for n in by["raw"][0]["tools"] | by["repair"][0]["tools"])   # RAW has no engines
    assert "set_param" not in by["raw"][0]["tools"] and "write_file" in by["raw"][0]["tools"]
    assert "write_file" not in by["engine"][0]["tools"] and "write_file" not in by["plan"][0]["tools"]
    assert seen["usage"] >= 9                                                   # usage reported to the evaluator per model call


def test_agreeing_answers_are_accepted_without_a_repair(tmp_path, monkeypatch):
    work = tmp_path / "c"
    work.mkdir()
    report = work / "report.txt"
    plan = {"deliverables": [str(report)], "steps": ["write the report"]}
    client = ScriptedClient(
        plan=[R(json.dumps(plan))],
        engine=[R(tables([], [length_row(2.5, basis="hand")]))],
        checklist=[R(json.dumps({"items": []}))],
        raw=[R(calls=[("write_file", {"path": str(report), "content": "length=2.5 m, as the brief states"})]),
             R(tables([], [length_row(2.5, basis="hand")], note="Report written."))])
    monkeypatch.setenv("MODEL_NAME", "fake")
    monkeypatch.setenv("PLE_MODE", "full")
    monkeypatch.setattr(serve, "make_client", lambda cfg, remote: client)
    seen = asyncio.run(run_session("Some task", str(work)))
    assert seen["error"] is None and "Report written." in seen["done"]
    assert "agree on 1 paired rows" in seen["done"] and "not that the answer is correct" in seen["done"]
    assert "repair" not in client.roles()
    assert "Unverified" in seen["done"] and "beam length" in seen["done"]      # a hand-computed number has no calculator behind it


def test_serve_survives_planner_failure_and_says_so(tmp_path, monkeypatch):
    work = tmp_path / "c"
    work.mkdir()
    from ple_harness import entry
    monkeypatch.setattr(entry, "PLAN_BACKOFF", (0, 0))     # retries are real; do not wait in a test
    client = ScriptedClient(plan=[R("no json")] * 12, raw=[R("Nothing to do; done."), R(tables(note="Nothing to check; done."))])
    monkeypatch.setenv("MODEL_NAME", "fake")
    monkeypatch.setenv("PLE_MODE", "plan")
    monkeypatch.setattr(serve, "make_client", lambda cfg, remote: client)
    seen = asyncio.run(run_session("Some task", str(work)))
    assert seen["error"] is None and "Nothing to check; done." in seen["done"]
    assert "planner failed" in seen["done"] and "No engine cross-check was run" in seen["done"]
    assert client.roles().count("plan") >= 2 and "engine" not in client.roles()


def test_mode_alone_skips_plan_and_engine(tmp_path, monkeypatch):
    work = tmp_path / "c"
    work.mkdir()
    client = ScriptedClient(raw=[R(tables(note="Done alone."))])
    monkeypatch.setenv("MODEL_NAME", "fake")
    monkeypatch.setenv("PLE_MODE", "alone")
    monkeypatch.setattr(serve, "make_client", lambda cfg, remote: client)
    seen = asyncio.run(run_session("Some task", str(work)))
    assert "Done alone." in seen["done"] and client.roles() == ["raw"]
    assert "BRIEF" not in client.calls[0]["first"]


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
    raw = RemoteToolbox(remote, None, engines=False)           # the RAW division: files yes, calculators and params no
    assert {s["name"] for s in raw.specs()} == {"bash", "read_file", "write_file"}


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
