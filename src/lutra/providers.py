"""Model providers. All are reached through their OpenAI-compatible endpoints."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    base_url: str
    env: str = ""                      # provider's usual key variable, checked after LUTRA_API_KEY
    needs_key: bool = True
    default_model: str = ""
    key_url: str = ""
    hint: str = ""
    token_param: str = "max_tokens"    # some APIs want max_completion_tokens
    extra_body: dict[str, Any] = field(default_factory=dict)

    @property
    def local(self) -> bool:
        return "localhost" in self.base_url or "127.0.0.1" in self.base_url

    def body(self) -> dict[str, Any]:
        return copy.deepcopy(self.extra_body)


PROVIDERS: dict[str, Provider] = {p.id: p for p in [
    Provider("deepseek", "DeepSeek", "https://api.deepseek.com", "DEEPSEEK_API_KEY",
             default_model="deepseek-flash", key_url="https://platform.deepseek.com/api_keys",
             hint="fast and cheap",
             # Thinking is on by default for DeepSeek; Lutra turns it off on every request.
             extra_body={"thinking": {"type": "disabled"}}),
    Provider("openai", "OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY",
             key_url="https://platform.openai.com/api-keys", token_param="max_completion_tokens"),
    Provider("anthropic", "Anthropic", "https://api.anthropic.com/v1/", "ANTHROPIC_API_KEY",
             key_url="https://console.anthropic.com/settings/keys"),
    Provider("gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/",
             "GEMINI_API_KEY", key_url="https://aistudio.google.com/apikey"),
    Provider("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY",
             key_url="https://openrouter.ai/keys", hint="many models, one key"),
    Provider("groq", "Groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY",
             key_url="https://console.groq.com/keys", hint="very fast"),
    Provider("mistral", "Mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY",
             key_url="https://console.mistral.ai/api-keys"),
    Provider("xai", "xAI", "https://api.x.ai/v1", "XAI_API_KEY", key_url="https://console.x.ai"),
    Provider("together", "Together AI", "https://api.together.xyz/v1", "TOGETHER_API_KEY",
             key_url="https://api.together.ai/settings/api-keys"),
    Provider("ollama", "Ollama", "http://localhost:11434/v1", needs_key=False,
             hint="local, no key"),
    Provider("lmstudio", "LM Studio", "http://localhost:1234/v1", needs_key=False,
             hint="local, no key"),
    Provider("custom", "Custom", "", needs_key=False, hint="any OpenAI-compatible URL"),
]}


def get(provider_id: str, base_url: str = "") -> Provider:
    """The provider preset, with a custom base URL applied when one is configured."""
    p = PROVIDERS.get(provider_id) or PROVIDERS["custom"]
    if base_url and base_url != p.base_url:
        from dataclasses import replace
        p = replace(p, base_url=base_url)
    return p


def clean_model_id(model_id: str) -> str:
    # Gemini lists models as "models/gemini-..." but accepts the short name.
    return model_id.removeprefix("models/")
