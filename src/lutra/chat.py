"""The conversation: history, tool rounds, trimming and friendly errors."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Callable

from . import prompt
from .client import Compat, build_request, make_client, stream_turn
from .tools import TOOLS, Executor

if TYPE_CHECKING:
    from .config import Config
    from .providers import Provider
    from .sysinfo import SysInfo
    from .theme import Theme
    from .ui import UI

MAX_TOOL_ROUNDS = 8


class ClientLoader:
    """Imports openai and builds the client in the background while the UI starts up."""

    def __init__(self, api_key: str | None, base_url: str, prewarm: bool = False,
                 factory: Callable[[str | None, str], Any] = make_client):
        self._client = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._load, args=(api_key, base_url, prewarm, factory),
                                        daemon=True)
        self._thread.start()

    def _load(self, key: str | None, base_url: str, prewarm: bool, factory) -> None:
        try:
            self._client = factory(key, base_url)
            if prewarm:  # open the TLS connection now so the first question skips the handshake
                try:
                    self._client.with_options(max_retries=0, timeout=5).models.list()
                except Exception:
                    pass
        except BaseException as e:  # surfaced on first use
            self._error = e

    def get(self):
        self._thread.join()
        if self._error:
            raise self._error
        return self._client


def friendly_error(e: BaseException, provider: "Provider | None" = None) -> str:
    name = provider.name if provider else "The provider"
    try:
        import openai
    except ImportError:
        return f"Something went wrong: {e.__class__.__name__}."
    if isinstance(e, openai.AuthenticationError):
        return f"{name} rejected the API key. Run lutra --setup to enter a new one."
    if isinstance(e, openai.PermissionDeniedError):
        return f"{name} refused access for this key or model."
    if isinstance(e, openai.RateLimitError):
        return f"{name} is rate limiting requests right now. Wait a few seconds and try again."
    if isinstance(e, openai.APITimeoutError):
        return f"{name} took too long to answer. Try again."
    if isinstance(e, openai.APIConnectionError):
        if provider and provider.local:
            return f"I can't reach {name} at {provider.base_url}. Is it running?"
        host = (provider.base_url.split("//", 1)[-1].split("/", 1)[0] if provider else "the provider")
        return f"I can't reach {host}. Check your network connection."
    if isinstance(e, openai.NotFoundError):
        return f"{name} doesn't know that model or address. Run lutra --setup to pick again."
    if isinstance(e, openai.APIStatusError):
        code = e.status_code
        if code == 402:
            return f"The {name} account is out of credit."
        if code >= 500:
            return f"{name} is having trouble (HTTP {code}). Try again in a moment."
        msg = str(getattr(e, "message", "") or "").splitlines()[0][:200]
        return f"{name} rejected the request (HTTP {code}). {msg}".strip()
    if isinstance(e, MissingModel):
        return str(e)
    return f"Something went wrong: {e.__class__.__name__}: {str(e)[:200]}"


class MissingModel(Exception):
    pass


class Chat:
    def __init__(self, ui: "UI", cfg: "Config", info: "SysInfo", theme: "Theme", client: ClientLoader,
                 provider: "Provider"):
        self.ui = ui
        self.cfg = cfg
        self.theme = theme
        self.client = client
        self.provider = provider
        self.model = cfg.model or provider.default_model
        self.compat = Compat.for_provider(provider)
        self.tools = Executor(ui, cfg, dest=provider.name)
        self.system = prompt.build(theme, info, str(self.tools.cwd))  # fixed for the whole session
        self.history: list[dict] = []

    def clear(self) -> None:
        self.history = []

    def _size(self) -> int:
        return sum(len(str(m.get("content") or "")) + len(str(m.get("tool_calls") or "")) for m in self.history)

    def trim(self) -> None:
        """Drop the oldest turns in one go (to half the limit), so the cached prefix stays stable
        for many requests instead of shifting on every single one."""
        if len(self.history) <= self.cfg.history_messages and self._size() <= self.cfg.history_chars:
            return
        max_msgs, max_chars = self.cfg.history_messages // 2, self.cfg.history_chars // 2
        while self.history and (len(self.history) > max_msgs or self._size() > max_chars):
            self.history.pop(0)
            while self.history and self.history[0]["role"] != "user":
                self.history.pop(0)  # never leave orphaned assistant/tool messages at the front

    def ask(self, text: str) -> bool:
        self.trim()
        mark = len(self.history)
        self.history.append({"role": "user", "content": text})
        partial: list[str] = []
        try:
            if not self.model:
                raise MissingModel("No model is set. Run lutra --setup to pick one.")
            client = self.client.get()
            for _ in range(MAX_TOOL_ROUNDS):
                partial.clear()
                self.ui.start_wait()
                res = self._stream(client, partial)
                self.ui.end_reply()
                self._debug(res)
                if res.finish_reason == "length":
                    self.ui.note("cut short (max_tokens reached)")
                if not res.tool_calls:
                    self.history.append({"role": "assistant", "content": res.content})
                    return True
                self.history.append({
                    "role": "assistant",
                    "content": res.content or None,
                    "tool_calls": [{"id": c["id"], "type": "function",
                                    "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                                   for c in res.tool_calls],
                })
                for call in res.tool_calls:
                    result = self.tools.run(call["name"], call["arguments"])
                    self.history.append({"role": "tool", "tool_call_id": call["id"], "content": result})
            self.ui.note("stopping here: too many tool steps in one answer")
            return True
        except KeyboardInterrupt:
            self.ui.abort_reply()
            # Keep the question and whatever was said, but drop half-finished tool rounds.
            del self.history[mark + 1:]
            said = "".join(partial)
            self.history.append({"role": "assistant", "content": (said + "\n[interrupted by the user]").strip()})
            self.ui.say(self.theme.stopped)
            return False
        except Exception as e:
            self.ui.abort_reply()
            del self.history[mark:]
            self.ui.error(friendly_error(e, self.provider))
            return False

    def _stream(self, client, partial: list[str]):
        """One completion. If the server rejects an optional parameter, adjust and retry."""
        import openai

        for attempt in range(4):
            req = build_request([{"role": "system", "content": self.system}, *self.history],
                                TOOLS, self.cfg.max_tokens, self.provider, self.model, self.compat)
            try:
                return stream_turn(client, req, lambda t: (partial.append(t), self.ui.feed(t)))
            except (openai.BadRequestError, openai.UnprocessableEntityError) as e:
                if partial or attempt == 3 or not self.compat.adapt(str(getattr(e, "message", e))):
                    raise
                if not self.compat.tools:
                    self.ui.note(f"{self.model} doesn't support tools here; answering without them")

    def _debug(self, res) -> None:
        if not self.ui.debug:
            return
        ttft = f"{res.ttft * 1000:.0f} ms" if res.ttft is not None else "n/a"
        line = f"first token {ttft} · total {res.total * 1000:.0f} ms"
        u = res.usage
        if u is not None:
            hit = getattr(u, "prompt_cache_hit_tokens", None)
            line += f" · in {u.prompt_tokens}" + (f" (cache hit {hit})" if hit is not None else "")
            line += f" · out {u.completion_tokens}"
        if res.saw_reasoning:
            line += " · WARNING: reasoning_content present"
        self.ui.debug_line(line)
