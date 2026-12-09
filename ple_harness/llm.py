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
import http.client
import json
import os
import random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any


class LLMError(RuntimeError):
    def __init__(self, msg: str = "", transient: bool = False):
        super().__init__(msg)
        self.transient = transient      # True: the endpoint was unavailable (5xx/429/network), worth retrying later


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
    tokens_cached: int = 0       # input tokens served from the provider's prompt cache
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
OVERLOAD_STATUS = {500, 502, 503, 504, 529}   # server-side trouble: back off far longer than for a 429
MAX_RETRY_AFTER = 900.0
SKIP_SIGNATURE = "skip_thought_signature_validator"   # Google's placeholder for calls it did not sign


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
                 max_output_tokens: int = 16_000, timeout: int = 600,
                 retry_waits: tuple = (5, 15, 30, 60, 120, 240),
                 overload_waits: tuple = (20, 45, 90, 180, 300, 300, 300, 300), anthropic_cache: bool = True,
                 on_usage=None, sleep=None):
        if provider not in DEFAULT_ENV:
            raise LLMError(f"unknown provider {provider!r}; use openai, anthropic or gemini")
        self.provider, self.model = provider, model
        self.base_url = (base_url or DEFAULT_BASE[provider]).rstrip("/")
        self.api_key = api_key
        self.price_in, self.price_out = price_in_per_m, price_out_per_m
        self.effort_extra = effort_extra or {}
        self.body_extra = body_extra or {}
        self.max_output_tokens = max_output_tokens
        self.timeout, self.retry_waits = timeout, tuple(retry_waits)
        self.overload_waits = tuple(overload_waits)
        self._sleep = sleep or time.sleep
        self.on_usage = on_usage     # called as on_usage(model, tokens_in, tokens_out, tokens_cached)
        self.anthropic_cache = anthropic_cache
        self._signer: dict[str, str] = {}   # thought signature -> model that produced it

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
        args = (cfg.provider, cfg.model, base, key, cfg.price_in_per_m, cfg.price_out_per_m,
                cfg.effort_extra, cfg.body_extra, cfg.max_output_tokens, cfg.request_timeout)
        fallbacks = [m.strip() for m in os.environ.get("DEBUG_FALLBACK_MODELS", "").split(",") if m.strip()]
        if fallbacks:                                   # debugging only, never set for a submission
            from .failover import FailoverClient
            return FailoverClient(*args, fallbacks=fallbacks)
        return cls(*args)

    def cost(self, r: LLMResponse) -> float:
        return r.tokens_in * self.price_in / 1e6 + r.tokens_out * self.price_out / 1e6

    # ------------------------------------------------------------------ public call
    def chat(self, system: str, messages: list[dict], tools: list[dict] | None = None,
             effort: str = "medium", timeout: float | None = None) -> LLMResponse:
        extra = {**self.body_extra, **self.effort_extra.get(effort, {})}
        build = {"openai": self._openai, "anthropic": self._anthropic, "gemini": self._gemini}[self.provider]
        url, headers, body, parse = build(system, _coalesce(messages), tools or [], extra)
        r = parse(self._post(url, headers, body, timeout or self.timeout))
        if self.on_usage:
            self.on_usage(self.model, r.tokens_in, r.tokens_out, r.tokens_cached)
        return r

    # ------------------------------------------------------------------ transport
    def _post(self, url: str, headers: dict, body: dict, timeout: float) -> dict:
        """POST with retries. 429 and network errors follow `retry_waits`; 5xx (503 above all) follow the much
        longer `overload_waits`, with +-20% jitter so parallel runs do not hammer the proxy in lockstep.
        A Retry-After header is honoured (never shortened). Other 4xx are raised at once."""
        data = json.dumps(body).encode()
        last, attempt = "", 0
        while True:
            req = urllib.request.Request(url, data=data, method="POST",
                                         headers={"Content-Type": "application/json", **headers})
            waits, retry_after = self.retry_waits, None
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "ignore")[:500]
                last = f"HTTP {e.code}: {text}"
                if e.code not in RETRY_STATUS:       # e.g. 400: retrying the same request cannot help
                    raise LLMError(last) from None
                if e.code in OVERLOAD_STATUS:
                    waits = self.overload_waits
                try:
                    retry_after = min(float(e.headers.get("Retry-After")), MAX_RETRY_AFTER)
                except (TypeError, ValueError):
                    pass
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError,
                    json.JSONDecodeError) as e:
                last = repr(e)
            if attempt >= len(waits):
                raise LLMError(f"request failed after {attempt + 1} attempts: {last}", transient=True)
            delay = waits[attempt] * random.uniform(0.8, 1.2)
            if retry_after is not None:
                delay = max(delay, retry_after)
            attempt += 1
            self._sleep(delay)

    # ------------------------------------------------------------------ OpenAI chat completions
    def _openai(self, system, messages, tools, extra):
        msgs: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant":
                d: dict = {"role": "assistant", "content": m.get("content") or None}
                if m.get("tool_calls"):
                    d["tool_calls"] = []
                    for i, c in enumerate(m["tool_calls"]):
                        tc = {"id": c["id"], "type": "function",
                              "function": {"name": c["name"], "arguments": json.dumps(c["args"])}}
                        ex = c.get("extra") or {}
                        sig = str(ex.get("extra_content"))
                        if ex.get("extra_content") and self._signer.get(sig, self.model) == self.model:
                            tc["extra_content"] = ex["extra_content"]
                        elif i == 0 and "gemini" in self.model:   # unsigned, or signed by another model
                            tc["extra_content"] = {"google": {"thought_signature": SKIP_SIGNATURE}}
                        d["tool_calls"].append(tc)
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
                extra_ = {"extra_content": c["extra_content"]} if c.get("extra_content") else {}
                if extra_:
                    self._signer[str(c["extra_content"])] = self.model
                calls.append(ToolCall(c["id"], c["function"]["name"], args, extra_))
            u = d.get("usage") or {}
            cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
            return LLMResponse(text=msg.get("content") or "", tool_calls=calls,
                               tokens_in=u.get("prompt_tokens", 0), tokens_out=u.get("completion_tokens", 0),
                               tokens_cached=cached, stop=ch.get("finish_reason") or "")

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
            return LLMResponse(text="".join(text), tool_calls=calls, tokens_in=tin,
                               tokens_out=u.get("output_tokens", 0),
                               tokens_cached=u.get("cache_read_input_tokens", 0), stop=d.get("stop_reason") or "",
                               native=[self._clean_block(b) for b in d["content"]])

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
                calls_ = m.get("tool_calls") or []
                sig = (calls_[0].get("extra") or {}).get("thoughtSignature") if calls_ else None
                switched = bool(calls_) and (self._signer.get(sig, self.model) != self.model if sig
                                             else "gemini" in self.model)
                if m.get("native") and not switched:
                    parts = copy.deepcopy(m["native"])
                else:
                    parts = [{"text": m["content"]}] if m.get("content") else []
                    for i, c in enumerate(m.get("tool_calls", [])):
                        p: dict = {"functionCall": {"name": c["name"], "args": c["args"]}}
                        if c.get("extra", {}).get("thoughtSignature") and not switched:
                            p["thoughtSignature"] = c["extra"]["thoughtSignature"]
                        elif i == 0 and switched:
                            p["thoughtSignature"] = SKIP_SIGNATURE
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
                    if extra_:
                        self._signer[p["thoughtSignature"]] = self.model
                    calls.append(ToolCall(f"call_{int(time.time() * 1000)}_{i}", fc["name"],
                                          fc.get("args") or {}, extra_))
                elif "text" in p and not p.get("thought"):
                    text.append(p["text"])
            u = d.get("usageMetadata") or {}
            return LLMResponse(text="".join(text), tool_calls=calls, tokens_in=u.get("promptTokenCount", 0),
                               tokens_out=u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0),
                               tokens_cached=u.get("cachedContentTokenCount", 0),
                               stop=cand.get("finishReason", ""), native=parts)

        base = self.base_url
        if base.endswith("/v1beta") or base.endswith("/v1"):
            url = f"{base}/models/{self.model}:generateContent"
        else:
            url = f"{base}/v1beta/models/{self.model}:generateContent"
        return url, {"x-goog-api-key": self.api_key}, body, parse
