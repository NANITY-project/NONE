import pytest

from ple_harness.failover import FailoverClient
from ple_harness.llm import LLMClient, LLMError

OK = {"choices": [{"message": {"content": "ok"}}]}
CALL = {"choices": [{"message": {"tool_calls": [{"id": "1", "function": {"name": "bash", "arguments": "{}"},
                                               "extra_content": {"google": {"thought_signature": "SIG"}}}]}}]}


def make(script):
    now, seen = [0.0], []
    c = FailoverClient("openai", "gemini-a", "http://x", "k", fallbacks=["gemini-b"],
                       clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))

    def post(url, headers, body, timeout):
        seen.append(body)
        r = script.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    c._post = post
    return c, seen


def limited():
    return LLMError("request failed after 1 attempts: HTTP 429: quota", transient=True)


def test_switches_on_rate_limit_and_waits_when_all_are_limited():
    c, seen = make([limited(), limited(), OK])
    assert c.chat("s", [{"role": "user", "content": "hi"}]).text == "ok"
    assert [b["model"] for b in seen] == ["gemini-a", "gemini-b", "gemini-b"]   # waits, stays on b


def test_missing_model_is_dropped_and_bad_request_is_raised():
    c, _ = make([LLMError("HTTP 404: no such model"), LLMError("HTTP 400: bad")])
    with pytest.raises(LLMError, match="400"):
        c.chat("s", [{"role": "user", "content": "hi"}])


def test_signature_replayed_to_same_model_and_replaced_after_switch():
    c, seen = make([CALL, OK, limited(), OK])
    history = [{"role": "user", "content": "hi"}]
    history += [c.chat("s", history).assistant_message(),
                {"role": "tool", "tool_call_id": "1", "name": "bash", "content": "x"}]
    c.chat("s", history)
    c.chat("s", history)
    sig = [b["messages"][2]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] for b in seen[1:]]
    assert sig == ["SIG", "SIG", "skip_thought_signature_validator"]


def test_off_unless_the_variable_is_set(monkeypatch):
    class Cfg:
        provider, model, base_url, base_url_env, api_key_env = "openai", "m", "", "", ""
        price_in_per_m = price_out_per_m = 0.0
        effort_extra, body_extra, max_output_tokens, request_timeout = {}, {}, 100, 10
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.delenv("DEBUG_FALLBACK_MODELS", raising=False)
    assert type(LLMClient.from_config(Cfg())) is LLMClient


def test_trace_shows_each_turn_and_tool_result(tmp_path):
    from ple_harness.config import Config
    from ple_harness.controller import StepInput
    from ple_harness.llm import LLMResponse, ToolCall
    from ple_harness.writer import LLMWriter

    class Client:
        model = "m"
        def __init__(self): self.n = 0
        def cost(self, r): return 0.0
        def chat(self, *a, **k):
            self.n += 1
            return LLMResponse(text="working", tool_calls=[ToolCall("1", "bash", {"command": "ls"})],
                               tokens_in=5, tokens_out=2) if self.n == 1 else LLMResponse(text="done")

    class Tools:
        def specs(self): return []
        def run(self, name, args): return "file.txt"

    seen = []
    w = LLMWriter(Client(), Tools(), Config(), "sys", trace=seen.append)
    w.step(StepInput(iteration=1, phase="design", effort="low", inbox=[], ledger=""))
    assert any("working" in t and "bash" in t for t in seen) and any("-> file.txt" in t for t in seen)
