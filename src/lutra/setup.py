"""First-run setup: pick a provider, enter a key, pick a model and a few preferences.

Runs once on first start (or with `lutra --setup`). Inline in the terminal, no backgrounds.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable, Sequence

from . import config, providers
from .config import Config
from .providers import PROVIDERS, Provider

if TYPE_CHECKING:
    from .ui import UI


class ProbeError(Exception):
    def __init__(self, kind: str, message: str = ""):
        super().__init__(message)
        self.kind = kind  # "auth" | "unreachable" | "other"


# --- talking to the provider ----------------------------------------------------------

def _classify(e: Exception) -> ProbeError:
    import openai

    if isinstance(e, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return ProbeError("auth", str(getattr(e, "message", e)))
    if isinstance(e, openai.APIConnectionError):
        return ProbeError("unreachable", str(e))
    return ProbeError("other", str(getattr(e, "message", e))[:200])


def list_models(provider: Provider, key: str | None) -> list[str]:
    """Model ids the provider offers. Also proves the key works."""
    from .client import make_client

    client = make_client(key, provider.base_url).with_options(max_retries=0, timeout=12)
    try:
        ids = sorted({providers.clean_model_id(m.id) for m in client.models.list()})
    except Exception as e:  # noqa: BLE001
        raise _classify(e) from None
    return ids


def test_model(provider: Provider, key: str | None, model: str) -> float:
    """Send a tiny streamed request. Returns seconds to first token, raises ProbeError."""
    from .client import Compat, build_request, make_client, stream_turn

    client = make_client(key, provider.base_url).with_options(max_retries=0, timeout=30)
    compat = Compat.for_provider(provider)
    msgs = [{"role": "user", "content": "Reply with the single word: ready"}]
    for attempt in range(3):
        try:
            res = stream_turn(client, build_request(msgs, None, 16, provider, model, compat), lambda t: None)
            return res.ttft or res.total
        except Exception as e:  # noqa: BLE001
            err = _classify(e)
            if err.kind == "other" and attempt < 2 and compat.adapt(str(err)):
                continue
            raise err from None
    raise ProbeError("other", "no answer")


# --- asking the user -------------------------------------------------------------------

class TtyPrompter:
    """Arrow-key menus and text prompts via prompt_toolkit."""

    def __init__(self, color: str, use_color: bool = True):
        from prompt_toolkit.styles import Style

        self.color = color
        self.style = Style.from_dict({
            "selected-option": f"bold {color}" if use_color else "bold",
            "number": "fg:ansibrightblack",
            "hint": "fg:ansibrightblack",
            "question": "bold",
            "completion-menu": "bg:default",
            "completion-menu.completion": "bg:default",
            "completion-menu.completion.current": f"bg:default bold {color}" if use_color else "reverse",
            "completion-menu.meta.completion": "bg:default",
            "scrollbar.background": "bg:default",
            "scrollbar.button": "bg:default",
        })

    def select(self, message: str, options: Sequence[tuple[Any, str, str]], default: Any = None) -> Any:
        from prompt_toolkit.shortcuts import choice

        opts = [(value, [("", label)] + ([("class:hint", f"  {hint}")] if hint else []))
                for value, label, hint in options]
        values = [o[0] for o in options]
        return choice(message=[("class:question", message)], options=opts,
                      default=default if default in values else values[0], style=self.style, symbol="›")

    def text(self, message: str, default: str = "", password: bool = False,
             completions: Sequence[str] | None = None, allow_empty: bool = False) -> str:
        from prompt_toolkit import prompt
        from prompt_toolkit.completion import FuzzyCompleter, WordCompleter

        completer = FuzzyCompleter(WordCompleter(list(completions), sentence=True)) if completions else None
        while True:
            value = prompt([("class:question", message)], default=default, is_password=password,
                           completer=completer, complete_while_typing=bool(completer),
                           style=self.style).strip()
            if value or allow_empty:
                return value


# --- the wizard -------------------------------------------------------------------------

LENGTHS = [(1024, "Short", "recommended, fastest"), (2048, "Medium", ""), (4096, "Long", "")]


def run(ui: "UI", cfg: Config, io: Any = None,
        probe: Callable[[Provider, str | None], list[str]] = list_models,
        check: Callable[[Provider, str | None, str], float] = test_model,
        keys_file=None, config_file=None) -> Config | None:
    """Returns the saved config, or None if cancelled. Nothing is written until the end."""
    import os

    os.environ.setdefault("PROMPT_TOOLKIT_NO_CPR", "1")
    io = io or TtyPrompter(ui.th.color, ui.color)
    ui.greet(f"Let's set up {ui.th.name}. Arrow keys to choose, Enter to confirm, Ctrl+C to cancel.")
    try:
        return _run(ui, cfg, io, probe, check, keys_file, config_file)
    except (KeyboardInterrupt, EOFError):
        ui.say("Setup cancelled. Nothing was changed.")
        return None


def _run(ui, cfg, io, probe, check, keys_file, config_file) -> Config:
    # 1. provider
    pid = io.select("Which AI provider?",
                    [(p.id, p.name, p.hint) for p in PROVIDERS.values()], default=cfg.provider)
    base_url = ""
    if pid == "custom":
        while not base_url.startswith(("http://", "https://")):
            base_url = io.text("Base URL (OpenAI-compatible, like http://localhost:8080/v1): ",
                               default=cfg.base_url if cfg.provider == "custom" else "")
        base_url = base_url.rstrip("/")
    prov = providers.get(pid, base_url)

    # 2. key
    key, new_key = _ask_key(ui, io, prov, keys_file)

    # 3. check the key, fetch models
    models: list[str] = []
    while True:
        try:
            models = probe(prov, key)
            ui.note(f"connected to {prov.name}" + (f", {len(models)} models available" if models else ""))
            break
        except ProbeError as e:
            if e.kind == "auth":
                ui.error(f"{prov.name} rejected that key.")
                if not (prov.needs_key or pid == "custom"):
                    break
                key, new_key = io.text("API key (hidden): ", password=True, allow_empty=pid == "custom"), True
                continue
            where = f"{prov.name} at {prov.base_url}" if prov.local or pid == "custom" else prov.name
            msg = f"I can't reach {where}." if e.kind == "unreachable" else "I couldn't list the models."
            ui.error(msg)
            nxt = io.select("What now?", [("retry", "Try again", ""),
                                          ("continue", "Continue anyway", "type the model name yourself")])
            if nxt == "continue":
                break

    # 4. model
    model = _ask_model(io, prov, cfg, models)

    # 5. quick test
    while True:
        try:
            t = check(prov, key, model)
            ui.note(f"{model} answered in {t * 1000:.0f} ms")
            break
        except ProbeError as e:
            ui.error(f"{model} didn't answer: {str(e)[:160] or e.kind}")
            nxt = io.select("What now?", [("model", "Pick another model", ""),
                                          ("keep", "Keep it anyway", ""),
                                          ("retry", "Try again", "")])
            if nxt == "model":
                model = _ask_model(io, prov, cfg, models)
            elif nxt == "keep":
                break

    # 6. preferences
    auto = io.select("Auto mode?", [
        (True, "On", "ordinary commands run without asking; risky and network ones still ask"),
        (False, "Off", "ask before every command")], default=cfg.auto)
    length = io.select("Answer length?", LENGTHS,
                       default=min((v for v, _, _ in LENGTHS), key=lambda v: abs(v - cfg.max_tokens)))
    confirm = io.select("Ask before sharing files and command output?", [
        (True, "Yes", "recommended"),
        (False, "No", "share automatically, secrets are still redacted")], default=cfg.confirm_send)

    # 7. save
    new = replace(cfg, provider=pid, model=model, base_url=base_url, auto=auto,
                  max_tokens=length, confirm_send=confirm)
    path = config.save(new, config_file)
    if new_key and key:
        config.save_key(pid, key, keys_file)
    ui.note(f"settings saved to {_tilde(path)}")
    if new_key and key:
        ui.note(f"key saved to {_tilde(keys_file or config.keys_path())} (only you can read it)")
    ui.say(f"All set: {prov.name}, {model}. Try: lutra \"what's using my disk space\"")
    return new


def _ask_key(ui, io, prov: Provider, keys_file) -> tuple[str | None, bool]:
    """Returns (key, whether it was newly typed and should be saved)."""
    optional = prov.id == "custom"
    if not prov.needs_key and not optional:
        return None, False
    existing, source = config.key_source(prov, keys_file)
    if existing:
        where = "saved key" if source == "keys.toml" else f"key from ${source}"
        keep = io.select(f"Use your {where}?", [(True, "Yes", ""), (False, "No", "enter a new key")])
        if keep:
            return existing, False
    if prov.key_url:
        ui.note(f"get a key at {prov.key_url}")
    hint = " (leave empty if none)" if optional else ""
    key = io.text(f"{prov.name} API key{hint} (hidden): ", password=True, allow_empty=optional)
    return (key or None), bool(key)


def _ask_model(io, prov: Provider, cfg: Config, models: list[str]) -> str:
    default = cfg.model if cfg.provider == prov.id and cfg.model else prov.default_model
    if models and len(models) <= 12:
        return io.select("Which model?", [(m, m, "default" if m == prov.default_model else "")
                                          for m in models],
                         default=default if default in models else models[0])
    if models:
        return io.text(f"Model ({len(models)} available; type to filter, Tab to browse): ",
                       default=default if default in models else "", completions=models)
    return io.text("Model name: ", default=default)


def _tilde(path) -> str:
    from pathlib import Path

    p, home = Path(path), Path.home()
    return "~/" + str(p.relative_to(home)) if p.is_relative_to(home) else str(p)


def needed(cfg: Config) -> bool:
    """Setup is needed when there is no usable key (or model) for the configured provider."""
    prov = providers.get(cfg.provider, cfg.base_url)
    if cfg.provider == "custom" and not cfg.base_url:
        return True
    if prov.needs_key and not config.api_key(prov):
        return True
    return not (cfg.model or prov.default_model)
