"""Chat client for any OpenAI-compatible provider. Streaming always on."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .providers import Provider


def make_client(api_key: str | None, base_url: str):
    """One client per process; the HTTP connection stays alive between requests."""
    from openai import OpenAI, Timeout  # lazy: this import is the slow part of startup

    return OpenAI(
        api_key=api_key or "not-needed",  # local servers ignore it, the SDK insists on one
        base_url=base_url,
        max_retries=2,  # SDK backs off on 429/5xx/connection errors, honouring Retry-After
        timeout=Timeout(90.0, connect=6.0),
    )


@dataclass
class Compat:
    """Request details that differ between providers. Adjusted at runtime if a server objects."""
    token_param: str = "max_tokens"
    stream_options: bool = True
    tools: bool = True

    @classmethod
    def for_provider(cls, provider: "Provider") -> "Compat":
        return cls(token_param=provider.token_param)

    def adapt(self, error_text: str) -> bool:
        """Change one setting in response to a 400/422 message. True if a retry makes sense."""
        t = error_text.lower()
        if "stream_options" in t and self.stream_options:
            self.stream_options = False
            return True
        if "max_completion_tokens" in t and self.token_param != "max_completion_tokens":
            self.token_param = "max_completion_tokens"
            return True
        if "max_tokens" in t and self.token_param != "max_tokens":
            self.token_param = "max_tokens"
            return True
        if ("tool" in t or "function" in t) and self.tools:
            self.tools = False
            return True
        return False


def build_request(messages: list[dict], tools: list[dict] | None, max_tokens: int,
                  provider: "Provider", model: str, compat: Compat | None = None) -> dict[str, Any]:
    compat = compat or Compat.for_provider(provider)
    req: dict[str, Any] = {
        "model": model,
        "messages": messages,
        compat.token_param: max_tokens,
        "stream": True,
    }
    if compat.stream_options:
        req["stream_options"] = {"include_usage": True}
    body = provider.body()  # e.g. DeepSeek: thinking disabled, on every request
    if body:
        req["extra_body"] = body
    if tools and compat.tools:
        req["tools"] = tools
    return req


@dataclass
class TurnResult:
    content: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    finish_reason: str | None = None
    usage: Any = None
    saw_reasoning: bool = False
    ttft: float | None = None
    total: float = 0.0


def stream_turn(client, request: dict, on_text: Callable[[str], None],
                on_stream: Callable[[Any], None] | None = None) -> TurnResult:
    """Run one streamed completion. Calls on_text for each content delta as it arrives."""
    res = TurnResult()
    calls: dict[int, dict] = {}
    t0 = time.perf_counter()
    stream = client.chat.completions.create(**request)
    if on_stream:
        on_stream(stream)  # lets the caller close it on Ctrl+C
    try:
        for chunk in stream:
            if getattr(chunk, "usage", None):
                res.usage = chunk.usage
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            delta = choice.delta
            if choice.finish_reason:
                res.finish_reason = choice.finish_reason
            if delta is None:
                continue
            extra = getattr(delta, "model_extra", None) or {}
            if getattr(delta, "reasoning_content", None) or extra.get("reasoning_content"):
                res.saw_reasoning = True
            if delta.content:
                if res.ttft is None:
                    res.ttft = time.perf_counter() - t0
                res.content += delta.content
                on_text(delta.content)
            for tc in delta.tool_calls or []:
                if res.ttft is None:
                    res.ttft = time.perf_counter() - t0
                slot = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function:
                    if tc.function.name:
                        slot["name"] += tc.function.name
                    if tc.function.arguments:
                        slot["arguments"] += tc.function.arguments
    finally:
        stream.close()
    res.tool_calls = [calls[i] for i in sorted(calls)]
    res.total = time.perf_counter() - t0
    return res
