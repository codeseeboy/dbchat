"""Tests that need no database: config, search, LLM adapter and answer comparison."""

import json
from datetime import datetime
from decimal import Decimal

import httpx
import pytest
import yaml

from dbchat.api.auth import ApiKeys
from dbchat.catalog.catalog import Catalog, search_tables
from dbchat.config import ConfigError, LLMConfig, load_project, load_projects
from dbchat.connectors.base import QueryResult, to_json_value
from dbchat.evaluate import same_answer
from dbchat.llm import http
from dbchat.llm.base import LLMError, Message, ToolCall, ToolSpec
from dbchat.llm.ollama import OllamaLLM
from dbchat.llm.openai_compatible import OpenAICompatibleLLM
from tests.conftest import ROOT, make_table


@pytest.fixture
def project_file(tmp_path):
    def write(change):
        data = yaml.safe_load((ROOT / "config" / "demo.yaml").read_text(encoding="utf-8"))
        change(data)
        path = tmp_path / "p.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return path

    return write


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["databases"]["shop"].update(hiden_columns=["customers.email"]),
        lambda d: d["roles"]["support"]["databases"].update(other=["*"]),
        lambda d: d["users"][0].update(role="nobody"),
        lambda d: d["users"].append(d["users"][0]),
    ],
)
def test_config_mistakes_stop_the_start(project_file, change):
    with pytest.raises(ConfigError):
        load_project(project_file(change))


def test_missing_config_directory(tmp_path):
    with pytest.raises(ConfigError):
        load_projects(tmp_path)


def test_hidden_column_that_does_not_exist_is_an_error(demo_config):
    class Fake:
        def introspect(self):
            return [make_table("customers", "id", "pw_hash")]

    with pytest.raises(ConfigError, match="password_hash"):
        Catalog("shop", demo_config.databases["shop"], Fake()).tables()


def test_api_keys_must_differ(demo_config, monkeypatch):
    class Fake:
        config = demo_config

    monkeypatch.setenv("DEMO_SUPPORT_KEY", "test-admin")
    with pytest.raises(ConfigError, match="same API key"):
        ApiKeys([Fake()])
    monkeypatch.setenv("DEMO_SUPPORT_KEY", "")
    with pytest.raises(ConfigError, match="not set"):
        ApiKeys([Fake()])


def test_search():
    tables = [make_table("orderItems", "id"), make_table("customers", "id", "country")]
    assert [t.name for t in search_tables(tables, "items of an order")] == ["orderItems"]
    assert [t.name for t in search_tables(tables, "Countries")] == ["customers"]
    assert search_tables(tables, "weather") == []


def test_json_values():
    assert to_json_value(Decimal("12.50")) == 12.5
    assert to_json_value(Decimal(3)) == 3
    assert to_json_value(float("nan")) == "nan"
    assert to_json_value([datetime(2025, 1, 2), b"x"]) == ["2025-01-02T00:00:00", "<binary>"]


def test_same_answer():
    def table(*rows):
        return QueryResult([], [list(row) for row in rows])

    expected = table(("a", 1.333333), ("b", 2))
    assert same_answer(expected, table((2, "x", "b"), (1.33, "y", "a")))
    assert not same_answer(expected, table((2, "x", "b"), (1.33, "y", "a")), ordered=True)
    assert not same_answer(expected, table(("a", 2), ("b", 1.33)))
    assert not same_answer(expected, table(("a", 1.33)))


@pytest.fixture
def make_llm(monkeypatch):
    monkeypatch.setattr(http.time, "sleep", lambda _: None)
    config = LLMConfig(
        provider="openai_compatible",
        model="m",
        base_url="http://llm/v1/",
        api_key_env="GROQ_API_KEY",
    )

    def make(*responses):
        queue, requests = list(responses), []

        def handler(request):
            requests.append(request)
            return queue.pop(0)

        llm = OpenAICompatibleLLM(config, httpx.MockTransport(handler))
        return llm, requests

    return make


def reply(**message):
    usage = {"prompt_tokens": 7, "completion_tokens": 3}
    return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage})


def call(name, arguments):
    return {"id": "1", "type": "function", "function": {"name": name, "arguments": arguments}}


def test_llm_request_and_response(make_llm):
    llm, requests = make_llm(
        reply(content=None, tool_calls=[call("a", '{"x": 1}'), call("b", "{bad"), call("c", "")])
    )
    messages = [
        Message("user", "hi"),
        Message("assistant", "", [ToolCall("9", "t", {"y": 2})]),
        Message("tool", "result", tool_call_id="9"),
    ]
    response = llm.complete(messages, [ToolSpec("t", "d", {"type": "object"})])
    assert [c.arguments for c in response.tool_calls] == [{"x": 1}, None, {}]
    assert (response.content, response.input_tokens, response.output_tokens) == ("", 7, 3)

    assert str(requests[0].url) == "http://llm/v1/chat/completions"
    assert requests[0].headers["authorization"] == "Bearer test-llm-key"
    body = json.loads(requests[0].content)
    assert body["tool_choice"] == "auto"
    assert body["messages"][1]["tool_calls"][0]["function"] == {
        "name": "t",
        "arguments": '{"y": 2}',
    }
    assert body["messages"][2] == {"role": "tool", "content": "result", "tool_call_id": "9"}


def test_llm_retries_only_what_can_recover(make_llm):
    broken_call = httpx.Response(400, json={"error": {"code": "tool_use_failed"}})
    failures = [httpx.Response(429), httpx.Response(503), broken_call]
    llm, requests = make_llm(*failures, reply(content="ok"))
    assert llm.complete([Message("user", "hi")], []).content == "ok"
    assert len(requests) == 4

    llm, requests = make_llm(httpx.Response(401))
    with pytest.raises(LLMError, match="401"):
        llm.complete([Message("user", "hi")], [])
    assert len(requests) == 1


def test_llm_without_key(make_llm, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    llm, requests = make_llm()
    with pytest.raises(LLMError, match="GROQ_API_KEY"):
        llm.complete([Message("user", "hi")], [])
    assert not requests


def test_ollama_request_and_response():
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        tool_call = {"function": {"name": "t", "arguments": {"x": 1}}}
        message = {"role": "assistant", "content": "", "tool_calls": [tool_call]}
        data = {"message": message, "prompt_eval_count": 7, "eval_count": 3}
        return httpx.Response(200, json=data)

    config = LLMConfig(
        provider="ollama",
        model="m",
        base_url="http://llm",
        context_tokens=16384,
        extra_body={"keep_alive": -1, "think": False},
    )
    llm = OllamaLLM(config, httpx.MockTransport(handler))
    messages = [
        Message("assistant", "", [ToolCall("9", "t", {"y": 2})]),
        Message("tool", "result", tool_call_id="9"),
    ]
    tools = [ToolSpec("t", "d", {"type": "object"})]
    response = llm.complete(messages, tools)
    assert (response.tool_calls[0].name, response.tool_calls[0].arguments) == ("t", {"x": 1})
    assert (response.input_tokens, response.output_tokens) == (7, 3)
    body = requests[0]
    assert (body["keep_alive"], body["think"], body["stream"]) == (-1, False, False)
    assert body["options"]["num_ctx"] == 16384
    assert body["messages"][1] == {"role": "tool", "content": "result", "tool_name": "t"}

    llm.complete(messages, tools, allow_tool_calls=False)
    assert "tools" not in requests[1]
