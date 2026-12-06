"""Provider-agnostic LLM client for the evaluator proxy (OpenAI / Anthropic / Gemini base URLs).

Stdlib only (urllib), so nothing extra has to be installed in the 2 CPU / 4 GB container.

Neutral message format used everywhere else in the harness:
    {"role": "user",      "content": str}
    {"role": "assistant", "content": str, "tool_calls": [{"id", "name", "args", "extra"}], "native": ...}
    {"role": "tool",      "tool_call_id": str, "name": str, "content": str}
`native` carries the provider's own assistant blocks (thinking blocks, thought signatures) and is
echoed back unchanged to the same provider, which some providers require for tool use with reasoning.

Request shapes follow each vendor's public API. The evaluator proxy's exact paths and env var
names are not verified: see Config.base_url / base_url_env / api_key_env.
"""
from __future__ import annotations

import copy
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any


class LLMError(RuntimeError):
    pass


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict
    extra: dict = field(default_factory=dict)   # provider-specific, e.g. Gemini thoughtSignature


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_in: int = 0           # includes cached input tokens (it is the context size)
    tokens_out: int = 0          # includes reasoning tokens where the provider reports them
    stop: str = ""
    native: Any = None

    def assistant_message(self) -> dict:
        return {"role": "assistant", "content": self.text, "native": self.native,
                "tool_calls": [{"id": c.id, "name": c.name, "args": c.args, "extra": c.extra}
                               for c in self.tool_calls]}


DEFAULT_ENV = {
    "openai": ("OPENAI_BASE_URL", "OPENAI_API_KEY"),
    "anthropic": ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY"),
    "gemini": ("GEMINI_BASE_URL", "GEMINI_API_KEY"),
}
DEFAULT_BASE = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com",
}
RETRY_STATUS = {408, 429, 500, 502, 503, 504, 529}


def _coalesce(messages: list[dict]) -> list[dict]:
    """Merge consecutive user messages (compaction can produce them)."""
    out: list[dict] = []
    for m in messages:
        if out and m["role"] == "user" and out[-1]["role"] == "user":
            out[-1] = {"role": "user", "content": out[-1]["content"] + "\n\n" + m["content"]}
        else:
            out.append(m)
    return out


class LLMClient:
    def __init__(self, provider: str, model: str, base_url: str = "", api_key: str = "",
                 price_in_per_m: float = 0.0, price_out_per_m: float = 0.0,
                 effort_extra: dict | None = None, body_extra: dict | None = None,
                 max_output_tokens: int = 16_000, timeout: int = 600, retries: int = 4,
                 anthropic_cache: bool = True):
        if provider not in DEFAULT_ENV:
            raise LLMError(f"unknown provider {provider!r}; use openai, anthropic or gemini")
        self.provider, self.model = provider, model
        self.base_url = (base_url or DEFAULT_BASE[provider]).rstrip("/")
        self.api_key = api_key
        self.price_in, self.price_out = price_in_per_m, price_out_per_m
        self.effort_extra = effort_extra or {}
        self.body_extra = body_extra or {}
        self.max_output_tokens = max_output_tokens
        self.timeout, self.retries = timeout, retries
        self.anthropic_cache = anthropic_cache

    # ------------------------------------------------------------------ construction
    @classmethod
    def from_config(cls, cfg) -> "LLMClient":
        env_base, env_key = DEFAULT_ENV.get(cfg.provider, ("", ""))
        env_base, env_key = cfg.base_url_env or env_base, cfg.api_key_env or env_key
        base = cfg.base_url or os.environ.get(env_base, "")
        key = os.environ.get(env_key, "")
        if not key and cfg.provider == "gemini":
            key = os.environ.get("GOOGLE_API_KEY", "")
        if not key:
            raise LLMError(f"no API key: set ${env_key} (or api_key_env in the config)")
        return cls(cfg.provider, cfg.model, base, key, cfg.price_in_per_m, cfg.price_out_per_m,
                   cfg.effort_extra, cfg.body_extra, cfg.max_output_tokens, cfg.request_timeout)

    def cost(self, r: LLMResponse) -> float:
        return r.tokens_in * self.price_in / 1e6 + r.tokens_out * self.price_out / 1e6

    # ------------------------------------------------------------------ public call
    def chat(self, system: str, messages: list[dict], tools: list[dict] | None = None,
             effort: str = "medium") -> LLMResponse:
        extra = {**self.body_extra, **self.effort_extra.get(effort, {})}
        build = {"openai": self._openai, "anthropic": self._anthropic, "gemini": self._gemini}[self.provider]
        url, headers, body, parse = build(system, _coalesce(messages), tools or [], extra)
        return parse(self._post(url, headers, body))

    # ------------------------------------------------------------------ transport
    def _post(self, url: str, headers: dict, body: dict) -> dict:
        data = json.dumps(body).encode()
        last = ""
        for attempt in range(self.retries):
            req = urllib.request.Request(url, data=data, method="POST",
                                         headers={"Content-Type": "application/json", **headers})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "ignore")[:500]
                last = f"HTTP {e.code}: {text}"
                if e.code not in RETRY_STATUS:
                    raise LLMError(last) from None
                delay = float(e.headers.get("Retry-After") or min(2 ** attempt * 2, 30))
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
                last = repr(e)
                delay = min(2 ** attempt * 2, 30)
            time.sleep(delay)
        raise LLMError(f"request failed after {self.retries} attempts: {last}")

    # ------------------------------------------------------------------ OpenAI chat completions
    def _openai(self, system, messages, tools, extra):
        msgs: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant":
                d: dict = {"role": "assistant", "content": m.get("content") or None}
                if m.get("tool_calls"):
                    d["tool_calls"] = [{"id": c["id"], "type": "function",
                                        "function": {"name": c["name"], "arguments": json.dumps(c["args"])}}
                                       for c in m["tool_calls"]]
                msgs.append(d)
            elif m["role"] == "tool":
                msgs.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
            else:
                msgs.append({"role": "user", "content": m["content"]})
        body: dict = {"model": self.model, "messages": msgs}
        if tools:
            body["tools"] = [{"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["parameters"]}} for t in tools]
        body.update(extra)

        def parse(d: dict) -> LLMResponse:
            try:
                ch = d["choices"][0]
                msg = ch["message"]
            except (KeyError, IndexError, TypeError):
                raise LLMError(f"unexpected OpenAI response: {str(d)[:300]}") from None
            calls = []
            for c in msg.get("tool_calls") or []:
                try:
                    args = json.loads(c["function"]["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = {"_raw": c["function"]["arguments"]}
                calls.append(ToolCall(c["id"], c["function"]["name"], args))
            u = d.get("usage") or {}
            return LLMResponse(msg.get("content") or "", calls, u.get("prompt_tokens", 0),
                               u.get("completion_tokens", 0), ch.get("finish_reason") or "", None)

        base = self.base_url
        return f"{base}/chat/completions", {"Authorization": f"Bearer {self.api_key}"}, body, parse

    # ------------------------------------------------------------------ Anthropic messages
    @staticmethod
    def _clean_block(b: dict) -> dict:
        keep = {"text": ("type", "text"), "tool_use": ("type", "id", "name", "input"),
                "thinking": ("type", "thinking", "signature"), "redacted_thinking": ("type", "data")}
        return {k: b[k] for k in keep.get(b.get("type"), ("type",)) if k in b}

    def _anthropic(self, system, messages, tools, extra):
        out: list[dict] = []

        def push(role: str, blocks: list[dict]) -> None:
            if out and out[-1]["role"] == role:
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": role, "content": blocks})

        for m in messages:
            if m["role"] == "assistant":
                if m.get("native"):
                    blocks = [self._clean_block(b) for b in m["native"]]
                else:
                    blocks = ([{"type": "text", "text": m["content"]}] if m.get("content") else [])
                    blocks += [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"]}
                               for c in m.get("tool_calls", [])]
                push("assistant", blocks or [{"type": "text", "text": "(no output)"}])
            elif m["role"] == "tool":
                push("user", [{"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}])
            else:
                push("user", [{"type": "text", "text": m["content"]}])

        sys_blocks: Any = system
        if self.anthropic_cache:
            sys_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
            if out:
                out = copy.deepcopy(out)
                out[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
        body: dict = {"model": self.model, "max_tokens": self.max_output_tokens,
                      "system": sys_blocks, "messages": out}
        if tools:
            body["tools"] = [{"name": t["name"], "description": t["description"],
                              "input_schema": t["parameters"]} for t in tools]
        body.update(extra)

        def parse(d: dict) -> LLMResponse:
            if "content" not in d:
                raise LLMError(f"unexpected Anthropic response: {str(d)[:300]}")
            text, calls = [], []
            for b in d["content"]:
                if b.get("type") == "text":
                    text.append(b.get("text", ""))
                elif b.get("type") == "tool_use":
                    calls.append(ToolCall(b["id"], b["name"], b.get("input") or {}))
            u = d.get("usage") or {}
            tin = (u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                   + u.get("cache_read_input_tokens", 0))
            return LLMResponse("".join(text), calls, tin, u.get("output_tokens", 0),
                               d.get("stop_reason") or "", [self._clean_block(b) for b in d["content"]])

        base = self.base_url
        url = f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"
        return url, {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}, body, parse

    # ------------------------------------------------------------------ Gemini generateContent
    @staticmethod
    def _gem_schema(s: Any) -> Any:
        if isinstance(s, dict):
            return {k: (v.upper() if k == "type" and isinstance(v, str) else LLMClient._gem_schema(v))
                    for k, v in s.items()}
        if isinstance(s, list):
            return [LLMClient._gem_schema(x) for x in s]
        return s

    def _gemini(self, system, messages, tools, extra):
        contents: list[dict] = []

        def push(role: str, parts: list[dict]) -> None:
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].extend(parts)
            else:
                contents.append({"role": role, "parts": parts})

        for m in messages:
            if m["role"] == "assistant":
                if m.get("native"):
                    parts = copy.deepcopy(m["native"])
                else:
                    parts = [{"text": m["content"]}] if m.get("content") else []
                    for c in m.get("tool_calls", []):
                        p: dict = {"functionCall": {"name": c["name"], "args": c["args"]}}
                        if c.get("extra", {}).get("thoughtSignature"):
                            p["thoughtSignature"] = c["extra"]["thoughtSignature"]
                        parts.append(p)
                push("model", parts or [{"text": "(no output)"}])
            elif m["role"] == "tool":
                push("user", [{"functionResponse": {"name": m["name"], "response": {"result": m["content"]}}}])
            else:
                push("user", [{"text": m["content"]}])

        body: dict = {"contents": contents, "systemInstruction": {"parts": [{"text": system}]}}
        if tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": t["name"], "description": t["description"],
                 "parameters": self._gem_schema(t["parameters"])} for t in tools]}]
        body.update(extra)

        def parse(d: dict) -> LLMResponse:
            try:
                cand = d["candidates"][0]
                parts = cand.get("content", {}).get("parts", [])
            except (KeyError, IndexError, TypeError):
                raise LLMError(f"unexpected Gemini response: {str(d)[:300]}") from None
            text, calls = [], []
            for i, p in enumerate(parts):
                if "functionCall" in p:
                    fc = p["functionCall"]
                    extra_ = {"thoughtSignature": p["thoughtSignature"]} if p.get("thoughtSignature") else {}
                    calls.append(ToolCall(f"call_{int(time.time() * 1000)}_{i}", fc["name"],
                                          fc.get("args") or {}, extra_))
                elif "text" in p and not p.get("thought"):
                    text.append(p["text"])
            u = d.get("usageMetadata") or {}
            return LLMResponse("".join(text), calls, u.get("promptTokenCount", 0),
                               u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0),
                               cand.get("finishReason", ""), parts)

        base = self.base_url
        if base.endswith("/v1beta") or base.endswith("/v1"):
            url = f"{base}/models/{self.model}:generateContent"
        else:
            url = f"{base}/v1beta/models/{self.model}:generateContent"
        return url, {"x-goog-api-key": self.api_key}, body, parse
