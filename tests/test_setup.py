"""The first-run setup wizard, driven with scripted answers."""

import os
import stat

import pytest

from lutra import config, providers, setup
from lutra.config import Config
from lutra.theme import load as load_theme
from lutra.ui import UI


class Script:
    """Answers questions in order. Each answer is (expected text in the question, value)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def _next(self, message):
        self.asked.append(message)
        want, value = self.answers.pop(0)
        assert want.lower() in message.lower(), f"expected a question about {want!r}, got {message!r}"
        if isinstance(value, BaseException):
            raise value
        return value

    def select(self, message, options, default=None):
        value = self._next(message)
        assert value in [o[0] for o in options]
        return value

    def text(self, message, default="", password=False, completions=None, allow_empty=False):
        return self._next(message)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for p in providers.PROVIDERS.values():
        if p.env:
            monkeypatch.delenv(p.env, raising=False)
    monkeypatch.delenv("LUTRA_API_KEY", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))


def ui():
    return UI(load_theme())


def run(io, probe=None, check=None, cfg=None):
    return setup.run(ui(), cfg or Config(), io,
                     probe=probe or (lambda p, k: ["deepseek-flash", "deepseek-v4-pro"]),
                     check=check or (lambda p, k, m: 0.3))


def test_full_setup_saves_config_and_private_key():
    io = Script(("provider", "deepseek"), ("api key", "sk-test-123"), ("model", "deepseek-flash"),
                ("auto", False), ("length", 2048), ("sharing", True))
    cfg = run(io)
    assert cfg and cfg.provider == "deepseek" and cfg.model == "deepseek-flash"
    loaded = config.load()
    assert (loaded.provider, loaded.model, loaded.auto, loaded.max_tokens) == ("deepseek", "deepseek-flash", False, 2048)
    keys = config.keys_path()
    assert stat.S_IMODE(os.stat(keys).st_mode) == 0o600
    assert config.api_key(providers.get("deepseek")) == "sk-test-123"
    assert "sk-test-123" not in config.config_path().read_text()


def test_bad_key_is_asked_again():
    calls = []

    def probe(p, k):
        calls.append(k)
        if k == "wrong":
            raise setup.ProbeError("auth")
        return ["gpt-x"]

    io = Script(("provider", "openai"), ("api key", "wrong"), ("api key", "right"), ("model", "gpt-x"),
                ("auto", True), ("length", 1024), ("sharing", True))
    cfg = run(io, probe=probe)
    assert calls == ["wrong", "right"] and cfg.model == "gpt-x"
    assert config.api_key(providers.get("openai")) == "right"


def test_local_provider_needs_no_key():
    io = Script(("provider", "ollama"), ("model", "llama-local"), ("auto", True), ("length", 1024),
                ("sharing", True))
    cfg = run(io, probe=lambda p, k: ["llama-local"])
    assert cfg.provider == "ollama" and not config.keys_path().exists()
    assert not any("key" in q.lower() for q in io.asked)


def test_custom_provider_asks_url_and_optional_key():
    io = Script(("provider", "custom"), ("base url", "not a url"), ("base url", "http://box:8080/v1/"),
                ("api key", ""), ("model name", "my-model"), ("auto", True), ("length", 1024),
                ("sharing", True))
    cfg = run(io, probe=lambda p, k: [])
    assert cfg.base_url == "http://box:8080/v1" and cfg.model == "my-model"
    assert config.load().base_url == "http://box:8080/v1"


def test_existing_env_key_can_be_kept_and_is_not_copied(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-from-env")
    io = Script(("provider", "deepseek"), ("key from $deepseek_api_key", True), ("model", "deepseek-flash"),
                ("auto", True), ("length", 1024), ("sharing", True))
    run(io)
    assert not config.keys_path().exists()


def test_unreachable_then_continue_lets_you_type_a_model():
    def probe(p, k):
        raise setup.ProbeError("unreachable")

    io = Script(("provider", "lmstudio"), ("what now", "continue"), ("model name", "qwen-local"),
                ("auto", True), ("length", 1024), ("sharing", True))
    assert run(io, probe=probe).model == "qwen-local"


def test_failed_model_test_offers_another_model():
    def check(p, k, m):
        if m == "deepseek-v4-pro":
            raise setup.ProbeError("other", "model not available")
        return 0.2

    io = Script(("provider", "deepseek"), ("api key", "k"), ("model", "deepseek-v4-pro"),
                ("what now", "model"), ("model", "deepseek-flash"), ("auto", True), ("length", 1024),
                ("sharing", True))
    assert run(io, check=check).model == "deepseek-flash"


def test_cancel_saves_nothing():
    io = Script(("provider", "deepseek"), ("api key", KeyboardInterrupt()))
    assert run(io) is None
    assert not config.config_path().exists() and not config.keys_path().exists()


def test_needed():
    assert setup.needed(Config())  # deepseek, no key anywhere
    assert not setup.needed(Config(provider="ollama", model="x"))
    assert setup.needed(Config(provider="ollama"))  # no model
    assert setup.needed(Config(provider="custom", model="x"))  # no URL


def test_key_resolution_order(monkeypatch):
    prov = providers.get("groq")
    config.save_key("groq", "from-file")
    assert config.key_source(prov) == ("from-file", "keys.toml")
    monkeypatch.setenv("GROQ_API_KEY", "from-env")
    assert config.key_source(prov) == ("from-env", "GROQ_API_KEY")
    monkeypatch.setenv("LUTRA_API_KEY", "from-lutra")
    assert config.key_source(prov) == ("from-lutra", "LUTRA_API_KEY")


def test_config_roundtrip_with_odd_strings():
    cfg = Config(provider="custom", base_url='http://x/"quoted"\\path', model="a/b:c")
    config.save(cfg)
    assert config.load() == cfg
