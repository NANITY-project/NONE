"""Tests for the model-facing layer. No real API is called: provider request/response shapes are
checked against a local fake HTTP server, and the pipeline is driven by a scripted fake client.
That verifies our code against our reading of each vendor's API, not against the evaluator proxy."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from ple_harness import cli
from ple_harness.auditor import LLMAuditor, describe_file
from ple_harness.checks import CheckResult, Registry
from ple_harness.config import Config
from ple_harness.controller import Controller, StepInput
from ple_harness.llm import LLMClient, LLMError, LLMResponse, ToolCall
from ple_harness.params import ParamStore
from ple_harness.tester import (extract_checklist, normalise_checklist, parse_json_block,
                                register_checklist, run_verifier)
from ple_harness.tools import Toolbox
from ple_harness.writer import LLMWriter

TOOL = {"name": "bash", "description": "run", "parameters": {"type": "object",
        "properties": {"command": {"type": "string"}}, "required": ["command"]}}


# ------------------------------------------------------------------ fake HTTP server
class Fake:
    def __init__(self, replies):
        self.requests, self.replies = [], list(replies)
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append({"path": self.path, "body": body,
                                       "headers": {k.lower(): v for k, v in self.headers.items()}})
                code, payload = outer.replies.pop(0)
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                if code == 429:
                    self.send_header("Retry-After", "0")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


HISTORY = [
    {"role": "user", "content": "go"},
    {"role": "assistant", "content": "", "native": None,
     "tool_calls": [{"id": "t1", "name": "bash", "args": {"command": "ls"}, "extra": {"thoughtSignature": "SIG"}}]},
    {"role": "tool", "tool_call_id": "t1", "name": "bash", "content": "exit 0\nfile"},
]


def test_anthropic_shape_and_parse():
    f = Fake([(200, {"content": [{"type": "text", "text": "hi"},
                                 {"type": "tool_use", "id": "u1", "name": "bash", "input": {"command": "ls"}}],
                     "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 7},
                     "stop_reason": "tool_use"})])
    try:
        c = LLMClient("anthropic", "m", f.url, "KEY", price_in_per_m=1e6, price_out_per_m=2e6)
        r = c.chat("SYS", HISTORY, [TOOL])
        req = f.requests[0]
        assert req["path"] == "/v1/messages" and req["headers"]["x-api-key"] == "KEY"
        b = req["body"]
        assert b["system"][0]["text"] == "SYS" and b["system"][0]["cache_control"]
        assert b["tools"][0]["input_schema"]["type"] == "object" and b["max_tokens"] == 16000
        assert b["messages"][1]["content"][0] == {"type": "tool_use", "id": "t1", "name": "bash",
                                                  "input": {"command": "ls"}}
        assert b["messages"][2]["role"] == "user" and b["messages"][2]["content"][0]["type"] == "tool_result"
        assert r.text == "hi" and r.tool_calls[0].args == {"command": "ls"}
        assert (r.tokens_in, r.tokens_out) == (15, 7) and c.cost(r) == 15 + 14
    finally:
        f.close()


def test_anthropic_native_blocks_roundtrip():
    f = Fake([(200, {"content": [{"type": "thinking", "thinking": "hm", "signature": "S", "extra": 1},
                                 {"type": "tool_use", "id": "u1", "name": "bash", "input": {}}], "usage": {}}),
              (200, {"content": [{"type": "text", "text": "ok"}], "usage": {}})])
    try:
        c = LLMClient("anthropic", "m", f.url + "/v1", "K")
        r = c.chat("S", [{"role": "user", "content": "x"}], [TOOL])
        assert f.requests[0]["path"] == "/v1/messages"          # base already ends in /v1
        msgs = [{"role": "user", "content": "x"}, r.assistant_message(),
                {"role": "tool", "tool_call_id": "u1", "name": "bash", "content": "r"}]
        c.chat("S", msgs, [TOOL])
        assistant = f.requests[1]["body"]["messages"][1]["content"]
        assert assistant[0] == {"type": "thinking", "thinking": "hm", "signature": "S"}   # echoed, cleaned
    finally:
        f.close()


def test_openai_shape_and_parse():
    f = Fake([(200, {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{\"command\": \"ls\"}"}}]},
        "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 20, "completion_tokens": 4}})])
    try:
        c = LLMClient("openai", "m", f.url + "/v1", "KEY", effort_extra={"high": {"reasoning_effort": "high"}})
        r = c.chat("SYS", HISTORY, [TOOL], effort="high")
        req = f.requests[0]
        assert req["path"] == "/v1/chat/completions" and req["headers"]["authorization"] == "Bearer KEY"
        b = req["body"]
        assert b["messages"][0] == {"role": "system", "content": "SYS"} and b["reasoning_effort"] == "high"
        assert b["messages"][2]["tool_calls"][0]["function"]["arguments"] == "{\"command\": \"ls\"}"
        assert b["messages"][3] == {"role": "tool", "tool_call_id": "t1", "content": "exit 0\nfile"}
        assert b["tools"][0]["function"]["parameters"]["type"] == "object"
        assert r.tool_calls[0].args == {"command": "ls"} and (r.tokens_in, r.tokens_out) == (20, 4)
    finally:
        f.close()


def test_gemini_shape_signature_roundtrip():
    f = Fake([(200, {"candidates": [{"content": {"parts": [
        {"functionCall": {"name": "bash", "args": {"command": "ls"}}, "thoughtSignature": "SIG2"}]},
        "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 3,
                                                      "thoughtsTokenCount": 2}})])
    try:
        c = LLMClient("gemini", "gm", f.url, "KEY")
        r = c.chat("SYS", HISTORY, [TOOL])
        req = f.requests[0]
        assert req["path"] == "/v1beta/models/gm:generateContent" and req["headers"]["x-goog-api-key"] == "KEY"
        b = req["body"]
        assert b["systemInstruction"]["parts"][0]["text"] == "SYS"
        assert b["tools"][0]["functionDeclarations"][0]["parameters"]["type"] == "OBJECT"
        model_part = b["contents"][1]["parts"][0]
        assert model_part["functionCall"]["name"] == "bash" and model_part["thoughtSignature"] == "SIG"
        assert b["contents"][2]["parts"][0]["functionResponse"]["name"] == "bash"
        assert r.tool_calls[0].extra == {"thoughtSignature": "SIG2"} and (r.tokens_in, r.tokens_out) == (9, 5)
    finally:
        f.close()


def test_retry_then_success_and_hard_error():
    f = Fake([(429, {"error": "slow"}), (200, {"content": [{"type": "text", "text": "ok"}], "usage": {}})])
    try:
        r = LLMClient("anthropic", "m", f.url, "K").chat("S", [{"role": "user", "content": "x"}])
        assert r.text == "ok" and len(f.requests) == 2
    finally:
        f.close()
    f = Fake([(400, {"error": "bad"})])
    try:
        with pytest.raises(LLMError, match="HTTP 400"):
            LLMClient("anthropic", "m", f.url, "K").chat("S", [{"role": "user", "content": "x"}])
        assert len(f.requests) == 1   # 4xx other than 429 is not retried
    finally:
        f.close()


def test_from_config_needs_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY"):
        LLMClient.from_config(Config(provider="anthropic", model="m"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://proxy/")
    c = LLMClient.from_config(Config(provider="anthropic", model="m"))
    assert c.base_url == "http://proxy" and c.api_key == "k"


# ------------------------------------------------------------------ tools
def test_toolbox_confinement_and_params(tmp_path):
    ps = ParamStore(tmp_path / "params.json")
    tb = Toolbox(tmp_path, ps)
    assert "outside workspace" in tb.run("write_file", {"path": "../evil.txt", "content": "x"})
    assert "reserved" in tb.run("write_file", {"path": ".ple/ledger.txt", "content": "x"})
    assert "reserved" in tb.run("read_file", {"path": ".ple/x"})
    assert "changed" in tb.run("set_param", {"name": "a.b", "value_json": "2.5"})
    assert ps.get("a.b") == 2.5
    # a file written straight to params.json is picked up by the store
    tb.run("write_file", {"path": "params.json", "content": json.dumps({"a": {"b": 9}})})
    assert ps.get("a.b") == 9
    assert "WARNING" in tb.run("write_file", {"path": "params.json", "content": "{bad"})
    assert ps.get("a.b") == 9                       # last good copy kept
    out = tb.run("bash", {"command": "echo hi; exit 3"})
    assert out.startswith("exit 3") and "hi" in out
    assert "timed out" in Toolbox(tmp_path, ps, bash_timeout=1).run("bash", {"command": "sleep 3"})
    assert "unknown tool" in tb.run("nope", {}) and "bad arguments" in tb.run("bash", {})


# ------------------------------------------------------------------ tester
def test_checklist_parsing_and_verifiers(tmp_path):
    raw = parse_json_block("Here:\n```json\n[{\"id\": \"C 1\", \"text\": \"len >= 2\", \"verifier\": \"print(1)\"},"
                           "{\"text\": \"looks tidy\", \"hard\": false}, {\"text\": \"\"}]\n```")
    items = normalise_checklist(raw)
    assert [i["id"] for i in items] == ["C1", "C2"] and items[1]["hard"] is False and items[1]["verifier"] is None
    with pytest.raises(ValueError):
        normalise_checklist([])

    (tmp_path / "out.txt").write_text("5")

    def v(src):
        s = tmp_path / "v.py"
        s.write_text(src)
        return run_verifier(s, tmp_path, tmp_path / "params.json", 5)

    ok = v('import json\nprint("noise")\nprint(json.dumps({"passed": True, "margin": 0.5, "detail": "fine"}))')
    assert ok.passed and ok.verified and ok.margin == 0.5
    bad = v('import json\nprint(json.dumps({"passed": False, "margin": -0.1, "detail": "short"}))')
    assert not bad.passed and bad.verified
    crash = v("raise SystemExit('boom')")
    assert crash.verified is False and crash.passed          # Tester bug cannot hard-fail the Writer
    (tmp_path / "v.py").write_text("import time; time.sleep(3)")
    slow = run_verifier(tmp_path / "v.py", tmp_path, tmp_path / "params.json", 1)
    assert slow.verified is False and "timed out" in slow.detail

    reg = Registry()
    register_checklist(reg, items, tmp_path / ".ple", tmp_path / "params.json")
    assert (tmp_path / ".ple" / "verifiers" / "C1.py").exists()
    res = {r.name: r for r in reg.run(__import__("ple_harness.checks", fromlist=["CheckContext"]).CheckContext(
        tmp_path, ParamStore(tmp_path / "params.json")))}
    assert res["C2"].verified is False and res["C2"].detail == "looks tidy" and res["C2"].hard is False


class ScriptedClient:
    """Fake LLMClient: dispatches on the system prompt; writer turns come from a script."""
    def __init__(self, writer_script=(), checklist=None, audit=None):
        self.writer = list(writer_script)
        self.checklist, self.audit_reply = checklist, audit
        self.calls: list[tuple[str, list[dict]]] = []

    def cost(self, r):
        return 0.01

    def chat(self, system, messages, tools=None, effort="medium", **kw):
        self.calls.append((system[:20], [dict(m) for m in messages]))
        if system.startswith("You are the Tester"):
            return LLMResponse(text=json.dumps(self.checklist), tokens_in=10, tokens_out=10)
        if system.startswith("You are the Planner"):
            return LLMResponse(text="1. build\n2. check", tokens_in=5, tokens_out=5)
        if system.startswith("You are the Auditor"):
            return LLMResponse(text=json.dumps(self.audit_reply), tokens_in=5, tokens_out=5)
        return self.writer.pop(0)


def R(text="", calls=(), tin=100):
    return LLMResponse(text=text, tool_calls=[ToolCall(f"id{i}", n, a) for i, (n, a) in enumerate(calls)],
                       tokens_in=tin, tokens_out=10)


def test_extract_checklist_retries_on_garbage():
    class C(ScriptedClient):
        n = 0

        def chat(self, system, messages, tools=None, effort="medium", **kw):
            C.n += 1
            return LLMResponse(text="not json" if C.n == 1 else '[{"text": "x"}]', tokens_in=1, tokens_out=1)

    items, tokens, _ = extract_checklist(C(), "spec", ["a.txt"])
    assert items[0]["id"] == "C1" and tokens == 4 and C.n == 2


# ------------------------------------------------------------------ writer + controller
def make_cfg(**kw):
    return Config(model="fake", required_files=["out.txt"], max_tool_turns=5, **kw)


def test_writer_loop_with_controller_fixes_failure(tmp_path):
    ps = ParamStore(tmp_path / "params.json")
    reg = Registry()
    reg.add("len_ok", lambda c: CheckResult(passed=c.params.get("beam.length") >= 2.0,
                                            detail=f"length={c.params.get('beam.length')} need>=2"))
    client = ScriptedClient([
        R(calls=[("write_file", {"path": "out.txt", "content": "v1"}),
                 ("set_param", {"name": "beam.length", "value_json": "0.5"})]),
        R("first draft"),
        R(calls=[("set_param", {"name": "beam.length", "value_json": "2.5"})]),
        R("fixed"),
    ])
    cfg = make_cfg()
    writer = LLMWriter(client, Toolbox(tmp_path, ps), cfg, "PREFIX")
    rep = Controller(tmp_path, cfg, ps, reg, writer).run()
    assert rep["stop_reason"] == "clean" and rep["iterations"] == 2 and rep["hard_fail"] == []
    second_step_user = [m for m in client.calls[2][1] if m["role"] == "user"][-1]["content"]
    assert "FAIL len_ok" in second_step_user and "length=0.5" in second_step_user
    assert rep["tokens"] > 0 and rep["cost_usd"] > 0


def test_writer_compaction_keeps_tool_results_paired(tmp_path):
    ps = ParamStore(tmp_path / "params.json")
    client = ScriptedClient([R(calls=[("bash", {"command": "echo a"})]), R("one"),
                             R(calls=[("bash", {"command": "echo b"})]), R("two"), R("three")])
    cfg = make_cfg(context_limit_tokens=1000)
    w = LLMWriter(client, Toolbox(tmp_path, ps), cfg, "PREFIX")
    w.step(StepInput(1, "design", "high", [], ""))
    w.step(StepInput(2, "design", "high", ["FAIL x: y"], ""))
    w.last_in = 10 ** 9
    w.step(StepInput(3, "design", "high", [], "TRIED AND FAILED (do not repeat these):\n- a"))
    msgs = w.ctx.messages
    assert msgs[0]["role"] == "user" and "compacted" in msgs[0]["content"] and "TRIED AND FAILED" in msgs[0]["content"]
    for i, m in enumerate(msgs):                       # every tool message follows its assistant tool call
        if m["role"] == "tool":
            prev = msgs[i - 1]
            assert prev["role"] == "tool" or (prev["role"] == "assistant" and prev["tool_calls"])
    assert len(msgs) < 10


def test_writer_llm_errors_escalate(tmp_path):
    class Bad(ScriptedClient):
        def chat(self, *a, **k):
            raise LLMError("down")

    w = LLMWriter(Bad(), Toolbox(tmp_path, ParamStore(tmp_path / "p.json")), make_cfg(), "P")
    for _ in range(2):
        out = w.step(StepInput(1, "design", "high", [], ""))
        assert out.tool_sig.startswith("llm_error") and not out.claims_done
    with pytest.raises(LLMError):
        w.step(StepInput(1, "design", "high", [], ""))


# ------------------------------------------------------------------ auditor
def test_auditor_verdicts_cap_and_fallback(tmp_path):
    (tmp_path / "out.txt").write_text("hello")
    cfg = make_cfg(max_audits=2)
    items = [CheckResult(name="C2", detail="looks tidy", verified=False)]
    a = LLMAuditor(ScriptedClient(audit={"passed": False, "issues": ["C2: messy"]}), tmp_path, "spec", ["out.txt"], cfg)
    out = a.audit(items)
    assert not out.passed and out.issues == ["C2: messy"] and out.tokens == 10
    seen = a.client.calls[0][1][0]["content"]
    assert "looks tidy" in seen and "=== out.txt ===\nhello" in seen
    a.audit(items)
    assert a.audit(items).passed                      # cap reached: stops blocking

    class Junk(ScriptedClient):
        def chat(self, *a, **k):
            return LLMResponse(text="I think it is fine", tokens_in=1, tokens_out=1)

    assert LLMAuditor(Junk(), tmp_path, "s", ["out.txt"], cfg).audit(items).passed


def test_describe_file_xlsx_and_binary(tmp_path):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active["A1"], wb.active["B1"] = 3, "=A1*2"
    wb.save(tmp_path / "t.xlsx")
    d = describe_file(tmp_path / "t.xlsx")
    assert "A1=3" in d and "B1='=A1*2'" in d
    (tmp_path / "b.bin").write_bytes(b"\xff\xfe\x00")
    assert "binary file" in describe_file(tmp_path / "b.bin") and describe_file(tmp_path / "zz") == "(missing)"


# ------------------------------------------------------------------ whole pipeline
def test_run_task_end_to_end(tmp_path):
    task = tmp_path / "task_in"
    task.mkdir()
    (task / "spec.md").write_text("Beam length must be 2.5 m. Report it in out.txt. Keep it tidy.")
    (task / "drawing.dxf").write_bytes(b"\x00\x01")
    verifier = ("import json, os\np = json.load(open(os.environ['PLE_PARAMS']))\nt = open('out.txt').read()\n"
                "print(json.dumps({'passed': str(p['beam']['length']) in t, 'margin': None, 'detail': t}))")
    checklist = [{"id": "C1", "text": "length is 2.5 m", "hard": True, "verifier": verifier},
                 {"id": "C2", "text": "report is tidy", "hard": False, "verifier": None}]
    client = ScriptedClient(
        writer_script=[
            R(calls=[("write_file", {"path": "out.txt", "content": "length=1.0"}),
                     ("set_param", {"name": "beam.length", "value_json": "2.5"})]), R("draft"),
            R(calls=[("write_file", {"path": "out.txt", "content": "length=2.5"})]), R("fixed"),
        ],
        checklist=checklist, audit={"passed": True, "issues": []})
    work = tmp_path / "work"
    rep = cli.run_task(make_cfg(), task, work, client=client)
    assert rep["stop_reason"] == "clean" and rep["iterations"] == 2
    assert (work / "task" / "spec.md").exists() and (work / ".ple" / "checklist.json").exists()
    assert (work / ".ple" / "verifiers" / "C1.py").exists() and (work / ".ple" / "plan.md").exists()
    assert rep["unverified"] == ["C2"]                                    # C2 was handed to the Auditor
    assert sum(1 for s, _ in client.calls if s.startswith("You are the Auditor")) == 1
    writer_prefixes = {m[0] for m in client.calls if m[0].startswith("You are the Writer")}
    assert len(writer_prefixes) == 1
    assert "drawing.dxf" in client.calls[0][1][0]["content"]              # non-text task files are listed

    # resuming reuses the cached checklist and plan: Tester and Planner are not called again
    client2 = ScriptedClient(writer_script=[R("nothing to do")], checklist=checklist, audit={"passed": True, "issues": []})
    cli.run_task(make_cfg(), task, work, client=client2)
    assert not any(s.startswith(("You are the Tester", "You are the Planner")) for s, _ in client2.calls)


def test_cli_init_and_missing_key(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "c.json"
    assert cli.main(["init-config", "--out", str(cfg), "--provider", "openai", "--model", "m"]) == 0
    assert json.loads(cfg.read_text())["provider"] == "openai"
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    (tmp_path / "t").mkdir()
    assert cli.main(["run", "--task-dir", str(tmp_path / "t"), "--workdir", str(tmp_path / "w"),
                     "--config", str(cfg)]) == 3
    assert "OPENAI_API_KEY" in capsys.readouterr().err
