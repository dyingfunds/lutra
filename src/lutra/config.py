"""Settings in ~/.config/lutra/config.toml; API keys in a separate keys.toml only you can read."""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

from .providers import Provider


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "lutra"


def cache_dir() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "lutra"


def state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "lutra"


def config_path() -> Path:
    return config_dir() / "config.toml"


def keys_path() -> Path:
    return config_dir() / "keys.toml"


@dataclass
class Config:
    provider: str = "deepseek"      # see providers.py
    model: str = ""                 # empty: the provider's default
    base_url: str = ""              # only for the "custom" provider
    max_tokens: int = 1024          # brief answers by default
    auto: bool = True               # auto mode: ordinary commands run without asking
    confirm_send: bool = True       # ask before sending files/logs/output
    history_messages: int = 30      # trimmed beyond this
    history_chars: int = 48_000     # ...or beyond this much text
    max_file_lines: int = 200       # lines of a file sent to the model
    debug: bool = False


_COMMENTS = {
    "provider": "deepseek, openai, anthropic, gemini, openrouter, groq, mistral, xai, together, ollama, lmstudio, custom",
    "model": "empty means the provider's default",
    "base_url": "only used by the custom provider",
    "max_tokens": "answer length limit",
    "auto": "run ordinary commands without asking (risky and network ones still ask)",
    "confirm_send": "ask before sharing files, logs and command output",
}


def load(path: Path | None = None) -> Config:
    path = path or config_path()
    cfg = Config()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return cfg
    for name, default in vars(Config()).items():
        if name in data and type(data[name]) is type(default):
            setattr(cfg, name, data[name])
    cfg.max_tokens = max(64, min(cfg.max_tokens, 16384))
    cfg.history_messages = max(4, cfg.history_messages)
    return cfg


def _toml(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return json.dumps(str(value))  # JSON strings are valid TOML basic strings


def save(cfg: Config, path: Path | None = None) -> Path:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lines = ["# Lutra settings. Run `lutra --setup` to change them interactively.", ""]
    for f in fields(Config):
        comment = f"  # {_COMMENTS[f.name]}" if f.name in _COMMENTS else ""
        lines.append(f"{f.name} = {_toml(getattr(cfg, f.name))}{comment}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# --- keys -------------------------------------------------------------------------

def _read_keys(path: Path | None = None) -> dict[str, str]:
    try:
        data = tomllib.loads((path or keys_path()).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    keys = data.get("keys", {})
    return {k: v for k, v in keys.items() if isinstance(v, str)} if isinstance(keys, dict) else {}


def save_key(provider_id: str, key: str | None, path: Path | None = None) -> Path:
    """Store (or with key=None, remove) a provider's key. The file is created 0600."""
    path = path or keys_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    keys = _read_keys(path)
    if key:
        keys[provider_id] = key.strip()
    else:
        keys.pop(provider_id, None)
    body = "# API keys for Lutra. Keep this file private.\n[keys]\n" + "".join(
        f"{name} = {json.dumps(value)}\n" for name, value in sorted(keys.items()))
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(body)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


def key_source(provider: Provider, path: Path | None = None) -> tuple[str | None, str]:
    """(key, where it came from). Order: LUTRA_API_KEY, the provider's own variable, keys.toml."""
    if os.environ.get("LUTRA_API_KEY", "").strip():
        return os.environ["LUTRA_API_KEY"].strip(), "LUTRA_API_KEY"
    if provider.env and os.environ.get(provider.env, "").strip():
        return os.environ[provider.env].strip(), provider.env
    saved = _read_keys(path).get(provider.id, "").strip()
    if saved:
        return saved, "keys.toml"
    return None, ""


def api_key(provider: Provider, path: Path | None = None) -> str | None:
    return key_source(provider, path)[0]
