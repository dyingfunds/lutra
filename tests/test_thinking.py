"""DeepSeek thinking mode must be off on every request, including follow-ups after tool calls.
Other providers must not receive DeepSeek-specific parameters."""

import os
from types import SimpleNamespace as NS

import pytest

from lutra import client as lclient
from lutra import providers
from lutra.chat import Chat, ClientLoader
from lutra.config import Config
from lutra.sysinfo import SysInfo
from lutra.theme import load as load_theme
from lutra.ui import UI

INFO = SysInfo("Arch Linux", "arch", "arch", "", "pacman", "", "systemd", "6.12")


def chunk(content=None, tool_calls=None, finish=None, usage=None):
    delta = NS(content=content, tool_calls=tool_calls, model_extra={})
    return NS(choices=[NS(delta=delta, finish_reason=finish)], usage=usage)


class Stream(list):
    def close(self):
        pass


class FakeClient:
    """First answer calls get_system_info, the follow-up answers in text."""

    def __init__(self):
        self.requests = []
        self.chat = NS(completions=NS(create=self.create))

    def create(self, **kw):
        self.requests.append(kw)
        if len(self.requests) == 1:
            tc = NS(index=0, id="call_1", function=NS(name="get_system_info", arguments="{}"))
            return Stream([chunk(tool_calls=[tc]), chunk(finish="tool_calls")])
        return Stream([chunk(content="You have "), chunk(content="plenty of RAM."), chunk(finish="stop")])


DEEPSEEK = providers.get("deepseek")


def run_chat(question="how much ram?", provider=DEEPSEEK, cfg=None):
    fake = FakeClient()
    loader = ClientLoader("k", provider.base_url, factory=lambda *a: fake)
    chat = Chat(UI(load_theme()), cfg or Config(), INFO, load_theme(), loader, provider)
    assert chat.ask(question)
    return fake, chat


def test_every_request_disables_thinking_and_uses_flash():
    fake, _ = run_chat()
    assert len(fake.requests) == 2  # initial + follow-up after the tool call
    for req in fake.requests:
        assert req["model"] == "deepseek-flash"
        assert req["extra_body"] == {"thinking": {"type": "disabled"}}
        assert "reasoning_effort" not in req
        assert "reasoning_effort" not in req["extra_body"]
        assert req["stream"] is True


def test_follow_up_carries_tool_result_and_same_system_prompt():
    fake, chat = run_chat()
    first, second = fake.requests
    assert first["messages"][0] == second["messages"][0]  # identical prefix: cacheable
    roles = [m["role"] for m in second["messages"]]
    assert roles == ["system", "user", "assistant", "tool"]
    assert second["messages"][-1]["tool_call_id"] == "call_1"
    assert chat.history[-1] == {"role": "assistant", "content": "You have plenty of RAM."}


def test_build_request_never_enables_thinking():
    req = lclient.build_request([{"role": "user", "content": "hi"}], None, 512, DEEPSEEK, "deepseek-flash")
    assert req["extra_body"]["thinking"]["type"] == "disabled"
    assert "tools" not in req and req["max_tokens"] == 512
    # Mutating one request must not leak into the preset.
    req["extra_body"]["thinking"] = {"type": "enabled"}
    assert DEEPSEEK.extra_body == {"thinking": {"type": "disabled"}}


@pytest.mark.parametrize("pid", [p for p in providers.PROVIDERS if p != "deepseek"])
def test_other_providers_get_no_deepseek_params(pid):
    prov = providers.get(pid, "http://localhost:9/v1" if pid == "custom" else "")
    fake, _ = run_chat(provider=prov, cfg=Config(provider=pid, model="some-model"))
    for req in fake.requests:
        assert "extra_body" not in req and "reasoning_effort" not in req
        assert req["model"] == "some-model"


def test_openai_uses_max_completion_tokens():
    req = lclient.build_request([], None, 100, providers.get("openai"), "m")
    assert req["max_completion_tokens"] == 100 and "max_tokens" not in req


def test_compat_adapts_to_server_complaints():
    c = lclient.Compat()
    assert c.adapt("Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead.")
    assert c.token_param == "max_completion_tokens"
    assert c.adapt("unknown field stream_options") and not c.stream_options
    assert c.adapt("this model does not support tools") and not c.tools
    assert not c.adapt("something unrelated")


def test_reasoning_content_is_detected():
    delta = NS(content="hi", tool_calls=None, model_extra={"reasoning_content": "hmm"})
    stream = Stream([NS(choices=[NS(delta=delta, finish_reason="stop")], usage=None)])
    fake = NS(chat=NS(completions=NS(create=lambda **kw: stream)))
    res = lclient.stream_turn(fake, {}, lambda t: None)
    assert res.saw_reasoning


def test_history_trims_at_user_boundaries():
    _, chat = run_chat()
    chat.cfg.history_messages = 6
    for i in range(10):
        chat.history += [{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": f"a{i}"}]
    chat.trim()
    assert len(chat.history) <= 3 and chat.history[0]["role"] == "user"


@pytest.mark.live
@pytest.mark.skipif(not os.environ.get("DEEPSEEK_API_KEY"), reason="needs DEEPSEEK_API_KEY")
def test_live_no_reasoning_content_even_after_tool_call():
    from lutra.tools import TOOLS

    c = lclient.make_client(os.environ["DEEPSEEK_API_KEY"], DEEPSEEK.base_url)
    msgs = [{"role": "system", "content": "Always call get_system_info first, then answer in 5 words."},
            {"role": "user", "content": "What kernel am I on?"}]
    r1 = lclient.stream_turn(c, lclient.build_request(msgs, TOOLS, 200, DEEPSEEK, "deepseek-flash"), lambda t: None)
    assert not r1.saw_reasoning
    assert r1.tool_calls, "expected a tool call"
    msgs.append({"role": "assistant", "content": r1.content or None, "tool_calls": [
        {"id": t["id"], "type": "function", "function": {"name": t["name"], "arguments": t["arguments"]}}
        for t in r1.tool_calls]})
    msgs += [{"role": "tool", "tool_call_id": t["id"], "content": "kernel 6.12.1"} for t in r1.tool_calls]
    r2 = lclient.stream_turn(c, lclient.build_request(msgs, TOOLS, 200, DEEPSEEK, "deepseek-flash"), lambda t: None)
    assert not r2.saw_reasoning
    assert r2.content
