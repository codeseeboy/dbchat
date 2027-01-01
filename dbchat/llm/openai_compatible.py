"""Adapter for every provider with an OpenAI-style /chat/completions endpoint."""

import json
from typing import Any

from dbchat.llm.base import LLMError, LLMResponse, Message, ToolCall
from dbchat.llm.http import HttpLLM, encode_tool


class OpenAICompatibleLLM(HttpLLM):
    def complete(self, messages, tools, allow_tool_calls=True) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": [_encode_message(message) for message in messages],
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            **self.config.extra_body,
        }
        if tools:
            body["tools"] = [encode_tool(tool) for tool in tools]
            body["tool_choice"] = "auto" if allow_tool_calls else "none"
        return _decode_response(self._post("/chat/completions", body))


def _encode_message(message: Message) -> dict[str, Any]:
    encoded: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        encoded["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": json.dumps(call.arguments or {})},
                **(message.raw or {}).get(call.id, {}),
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id:
        encoded["tool_call_id"] = message.tool_call_id
    return encoded


def _decode_response(data: dict[str, Any]) -> LLMResponse:
    try:
        message = data["choices"][0]["message"]
        calls = [
            ToolCall(
                id=call.get("id") or f"call_{index}",
                name=call["function"]["name"],
                arguments=_decode_arguments(call["function"].get("arguments")),
            )
            for index, call in enumerate(message.get("tool_calls") or [])
        ]
        # Gemini signs its tool calls here and rejects the next step without the signature.
        extras = {
            call.id: {"extra_content": sent["extra_content"]}
            for call, sent in zip(calls, message.get("tool_calls") or [], strict=True)
            if sent.get("extra_content")
        }
    except (KeyError, IndexError, TypeError) as error:
        raise LLMError("the LLM sent an unexpected response") from error
    usage = data.get("usage") or {}
    return LLMResponse(
        content=message.get("content") or "",
        tool_calls=calls,
        input_tokens=usage.get("prompt_tokens") or 0,
        output_tokens=usage.get("completion_tokens") or 0,
        raw=extras,
    )


def _decode_arguments(raw: Any) -> dict[str, Any] | None:
    if raw is None or raw == "":
        return {}
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None
    if value is None:  # some models send "null" for a tool without arguments
        return {}
    return value if isinstance(value, dict) else None
