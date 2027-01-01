"""Adapter for Claude, through the official SDK (it also retries)."""

from typing import Any

import anthropic

from dbchat.config import ConfigError, LLMConfig, require_env
from dbchat.llm.base import LLM, LLMError, LLMResponse, Message, ToolCall

DEFAULT_MAX_TOKENS = 16_000  # Claude's thinking counts towards the limit
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# When a safety check declines a question, the API can let another Claude model answer it.
FALLBACK_MODELS = {
    "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-6", "claude-opus-5-5",
    "claude-opus-5", "claude-sonnet-5-6", "claude-sonnet-5-5",
}  # fmt: skip


class AnthropicLLM(LLM):
    def __init__(self, config: LLMConfig, http_client: Any = None):
        super().__init__(config)
        if "temperature" in config.model_fields_set:
            raise ConfigError("llm.temperature: current Claude models reject it, remove it")
        self._max_tokens = (
            config.max_tokens if "max_tokens" in config.model_fields_set else DEFAULT_MAX_TOKENS
        )
        self._http_client = http_client
        self._client: anthropic.Anthropic | None = None

    def _connect(self) -> anthropic.Anthropic:
        if self._client is None:
            settings: dict[str, Any] = {"timeout": self.config.timeout_seconds, "max_retries": 3}
            if self.config.api_key_env:
                settings["api_key"] = require_env(self.config.api_key_env)
            if self.config.base_url:
                settings["base_url"] = self.config.base_url
            if self._http_client:
                settings["http_client"] = self._http_client
            self._client = anthropic.Anthropic(**settings)
        return self._client

    def complete(self, messages, tools, allow_tool_calls=True) -> LLMResponse:
        request: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": self._max_tokens,
            "system": "\n\n".join(m.content for m in messages if m.role == "system"),
            "messages": _encode_messages(messages),
            "cache_control": {"type": "ephemeral"},  # each step repeats the ones before it
        }
        if tools:
            request["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools
            ]
            request["tool_choice"] = {"type": "auto" if allow_tool_calls else "none"}
        if self.config.model in FALLBACK_MODELS:
            request |= {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        if self.config.extra_body:
            request["extra_body"] = self.config.extra_body
        try:
            return _decode_response(self._connect().beta.messages.create(**request))
        except anthropic.APIStatusError as error:
            raise LLMError(f"HTTP {error.status_code}: {error.message[:300]}") from error
        except anthropic.APIConnectionError as error:
            raise LLMError(f"cannot reach the LLM: {type(error).__name__}") from error
        except (anthropic.AnthropicError, ConfigError) as error:
            raise LLMError(str(error)) from error

    def close(self) -> None:
        if self._client:
            self._client.close()


def _encode_messages(messages: list[Message]) -> list[dict[str, Any]]:
    encoded: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "tool":
            result = {
                "type": "tool_result",
                "tool_use_id": message.tool_call_id,
                "content": message.content,
            }
            # All results of one step belong in one message.
            if encoded and encoded[-1]["role"] == "user" and isinstance(
                encoded[-1]["content"], list
            ):  # fmt: skip
                encoded[-1]["content"].append(result)
            else:
                encoded.append({"role": "user", "content": [result]})
        elif message.role != "system":
            # Claude's own blocks go back unchanged: they include its signed thinking.
            encoded.append({"role": message.role, "content": message.raw or message.content})
    return encoded


def _decode_response(response: Any) -> LLMResponse:
    if response.stop_reason == "refusal":
        raise LLMError("the LLM declined this question")
    if response.stop_reason not in ("end_turn", "tool_use", "stop_sequence"):
        # For example max_tokens: a half-written tool call must not run.
        raise LLMError(f"the LLM stopped early: {response.stop_reason}")
    usage = response.usage
    return LLMResponse(
        content="".join(block.text for block in response.content if block.type == "text"),
        tool_calls=[
            ToolCall(block.id, block.name, block.input if isinstance(block.input, dict) else None)
            for block in response.content
            if block.type == "tool_use"
        ],
        input_tokens=usage.input_tokens
        + (usage.cache_read_input_tokens or 0)
        + (usage.cache_creation_input_tokens or 0),
        output_tokens=usage.output_tokens,
        raw=response.content,
    )
