"""Claude and Gemini adapters, against recorded response shapes. No request leaves the computer."""

import json

import httpx
import httpx2
import pytest

from dbchat.config import ConfigError, LLMConfig
from dbchat.llm import create_llm
from dbchat.llm.anthropic import AnthropicLLM
from dbchat.llm.base import LLMError, Message, ToolSpec
from dbchat.llm.openai_compatible import OpenAICompatibleLLM

TOOLS = [ToolSpec("t", "d", {"type": "object", "properties": {}})]
THINKING = {"type": "thinking", "thinking": "", "signature": "signed"}


def claude(*replies, **settings):
    queue, requests = list(replies), []

    def handler(request):
        requests.append(request)
        status, body = queue.pop(0)
        return httpx2.Response(status, json=body)

    config = LLMConfig(
        provider="anthropic", model="claude-opus-5-6", api_key_env="GROQ_API_KEY", **settings
    )
    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    return AnthropicLLM(config, client), requests


def message(*content, stop="end_turn"):
    usage = {"input_tokens": 5, "output_tokens": 3, "cache_read_input_tokens": 100}
    return 200, {
        "id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
        "content": list(content), "stop_reason": stop, "usage": usage,
    }  # fmt: skip


def test_claude_tool_step():
    calls = [{"type": "tool_use", "id": i, "name": "t", "input": {"x": 1}} for i in ("a", "b")]
    llm, requests = claude(
        message(THINKING, *calls, stop="tool_use"), message({"type": "text", "text": "Done"})
    )
    history = [Message("system", "rules"), Message("user", "hi")]
    first = llm.complete(history, TOOLS)
    assert [(c.id, c.arguments) for c in first.tool_calls] == [("a", {"x": 1}), ("b", {"x": 1})]
    assert (first.input_tokens, first.output_tokens) == (105, 3)

    history.append(Message("assistant", first.content, first.tool_calls, raw=first.raw))
    history += [Message("tool", "1", tool_call_id="a"), Message("tool", "2", tool_call_id="b")]
    history.append(Message("user", "Answer now."))
    assert llm.complete(history, TOOLS, allow_tool_calls=False).content == "Done"

    one, two = (json.loads(request.content) for request in requests)
    assert requests[0].headers["authorization"] == "Bearer test-llm-key"
    assert "temperature" not in one and one["system"] == "rules"
    assert (one["tool_choice"], two["tool_choice"]) == ({"type": "auto"}, {"type": "none"})
    _, assistant, results, last = two["messages"]
    assert assistant["content"][0]["signature"] == "signed"
    assert [r["tool_use_id"] for r in results["content"]] == ["a", "b"]
    assert last["content"] == "Answer now."
    assert two["messages"][:1] == one["messages"]


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_claude_unfinished_answers_are_errors(stop):
    call = {"type": "tool_use", "id": "a", "name": "t", "input": {}}
    llm, _ = claude(message(call, stop=stop))
    with pytest.raises(LLMError):
        llm.complete([Message("user", "hi")], TOOLS)


def test_claude_errors(monkeypatch):
    error = {"type": "error", "error": {"type": "authentication_error", "message": "no"}}
    llm, requests = claude((401, error))
    with pytest.raises(LLMError, match="401"):
        llm.complete([Message("user", "hi")], [])
    monkeypatch.delenv("GROQ_API_KEY")
    llm, requests = claude()
    with pytest.raises(LLMError, match="GROQ_API_KEY"):
        llm.complete([Message("user", "hi")], [])
    assert not requests


def test_claude_config():
    with pytest.raises(ConfigError, match="temperature"):
        claude(temperature=0.1)
    assert isinstance(create_llm(LLMConfig(provider="anthropic", model="m")), AnthropicLLM)


def test_gemini_gets_its_signature_back():
    signature = {"google": {"thought_signature": "signed"}}
    call = {"id": "1", "type": "function", "function": {"name": "t", "arguments": "{}"}}
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        reply = {"content": None, "tool_calls": [{**call, "extra_content": signature}]}
        return httpx.Response(200, json={"choices": [{"message": reply}]})

    config = LLMConfig(provider="openai_compatible", model="m", base_url="http://llm")
    llm = OpenAICompatibleLLM(config, httpx.MockTransport(handler))
    first = llm.complete([Message("user", "hi")], TOOLS)
    llm.complete([Message("assistant", "", first.tool_calls, raw=first.raw)], TOOLS)
    assert requests[1]["messages"][0]["tool_calls"][0]["extra_content"] == signature
