"""What the Anthropic adapter may send, per model and per SDK version.

* Claude 4.7 and later reject any ``temperature`` / ``top_p`` but the default, and
  SDK 2.0 dropped both parameters for every model (passing one is a TypeError).
* Some models reject a forced ``tool_choice``.
* ``messages.stream()`` takes no ``stream`` argument; passing one broke every
  streamed (i.e. every agent) turn.

The stub's methods carry the real SDK signatures, so an argument the installed SDK
does not know fails here the way it does in production.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

pytest.importorskip("anthropic")
pytest.importorskip("openai")

from anthropic.resources.messages import AsyncMessages  # noqa: E402

from app.lib.llm import anthropic as adapter  # noqa: E402

_TOOLS = [{
    "type": "function",
    "function": {"name": "record", "parameters": {"type": "object", "properties": {}}},
}]
_NAMED = {"type": "function", "function": {"name": "record"}}
_MSGS = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "x"}]

_REJECT_FORCED = [
    "claude-fable-5-1", "claude-fable-5-2", "claude-opus-5-5", "claude-opus-5-6",
    "claude-sonnet-5-5", "claude-sonnet-5-6",
]


class _Captured(Exception):
    pass


def _send(model: str, method: str, **kwargs) -> dict:
    """The params ``method`` hands to the SDK for ``model``."""
    captured: dict = {}

    def _record(sdk_method):
        def call(**params):
            inspect.signature(sdk_method).bind(None, **params)
            captured.update(params)
            raise _Captured()
        return call

    class _Client:
        class messages:
            create = staticmethod(_record(AsyncMessages.create))
            stream = staticmethod(_record(AsyncMessages.stream))

    p = adapter.AnthropicLLMProvider.__new__(adapter.AnthropicLLMProvider)
    p.model_name = model
    p.default_reasoning_effort = None
    p.client = _Client()

    async def _drain():
        async for _ in getattr(p, method)(messages=_MSGS, **kwargs):
            pass

    with pytest.raises(Exception):
        asyncio.run(_drain())
    assert captured, "the SDK rejected the arguments"
    return captured


both_methods = pytest.mark.parametrize("method", ["chat_completion", "chat_completion_stream"])


@both_methods
def test_an_agent_turn_is_accepted_by_the_installed_sdk(method):
    sent = _send("claude-opus-5-6", method, tools=_TOOLS, tool_choice="auto",
                 temperature=1.0, max_tokens=32768)
    assert sent["max_tokens"] == 32768
    assert "stream" not in sent


@pytest.mark.parametrize("model, accepts", [
    ("claude-3-5-haiku-20241022", True), ("claude-opus-4-20250514", True),
    ("claude-opus-4-1", True), ("claude-sonnet-4-5-20250929", True),
    ("claude-haiku-4-5", True), ("claude-sonnet-4-6", True), ("claude-opus-4-6", True),
    ("claude-opus-4-7", False), ("claude-opus-4-8", False), ("claude-opus-5", False),
    ("claude-sonnet-5-6", False), ("claude-haiku-5-5", False), ("claude-fable-5-2", False),
    ("claude-some-future-model", False),
])
def test_sampling_goes_only_to_models_that_take_it(monkeypatch, model, accepts):
    monkeypatch.setattr(adapter, "_SDK_TAKES_SAMPLING", True)
    want = {"temperature": 0, "top_p": 0.5} if accepts else {}
    assert adapter._sampling_params(model, 0, 0.5) == want
    assert adapter._sampling_params(model, None, None) == {}


def test_sampling_is_never_sent_through_sdk_2(monkeypatch):
    monkeypatch.setattr(adapter, "_SDK_TAKES_SAMPLING", False)
    assert adapter._sampling_params("claude-sonnet-4-6", 0, None) == {}


def test_the_sdk_flag_matches_the_installed_sdk():
    assert adapter._SDK_TAKES_SAMPLING is (
        "temperature" in inspect.signature(AsyncMessages.create).parameters
    )


@both_methods
@pytest.mark.parametrize("model", _REJECT_FORCED)
def test_a_forced_tool_becomes_a_request_where_it_is_rejected(model, method):
    sent = _send(model, method, tools=_TOOLS, tool_choice=_NAMED, parallel_tool_calls=False)
    assert sent["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    assert sent["system"] == "Be brief.\n\nReply by calling the `record` tool."


@both_methods
@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-opus-5", "claude-sonnet-4-6"])
def test_a_forced_tool_stays_forced_elsewhere(model, method):
    sent = _send(model, method, tools=_TOOLS, tool_choice=_NAMED)
    assert sent["tool_choice"] == {"type": "tool", "name": "record"}
    assert sent["system"] == "Be brief."


@pytest.mark.parametrize("tool_choice, wire", [("auto", "auto"), ("none", "none")])
def test_unforced_choices_leave_the_prompt_alone(tool_choice, wire):
    sent = _send("claude-opus-5-6", "chat_completion", tools=_TOOLS, tool_choice=tool_choice)
    assert sent["tool_choice"] == {"type": wire}
    assert sent["system"] == "Be brief."
