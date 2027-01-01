"""Adapter for Ollama's own API.

Ollama also has an OpenAI-style API, but that one cannot set the context size.
"""

from typing import Any

from dbchat.llm.base import LLMError, LLMResponse, Message, ToolCall
from dbchat.llm.http import HttpLLM, encode_tool


class OllamaLLM(HttpLLM):
    def complete(self, messages, tools, allow_tool_calls=True) -> LLMResponse:
        options: dict[str, Any] = {
            "temperature": self.config.temperature,
            "num_predict": self.config.max_tokens,
            # Some models set a high penalty, which hurts SQL: it has to repeat names.
            "presence_penalty": 0,
        }
        if self.config.context_tokens:
            options["num_ctx"] = self.config.context_tokens
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": _encode_messages(messages),
            "stream": False,
            "options": options,
            **self.config.extra_body,
        }
        if tools and allow_tool_calls:  # Ollama has no tool_choice
            body["tools"] = [encode_tool(tool) for tool in tools]
        return _decode_response(self._post("/api/chat", body))


def _encode_messages(messages: list[Message]) -> list[dict[str, Any]]:
    encoded, tool_names = [], {}
    for message in messages:
        item: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_calls:
            tool_names.update({call.id: call.name for call in message.tool_calls})
            item["tool_calls"] = [
                {"function": {"name": call.name, "arguments": call.arguments or {}}}
                for call in message.tool_calls
            ]
        if message.role == "tool":
            item["tool_name"] = tool_names.get(message.tool_call_id, "")
        encoded.append(item)
    return encoded


def _decode_response(data: dict[str, Any]) -> LLMResponse:
    try:
        message = data["message"]
        calls = []
        for index, call in enumerate(message.get("tool_calls") or []):
            arguments = call["function"].get("arguments") or {}
            valid = arguments if isinstance(arguments, dict) else None
            calls.append(ToolCall(f"call_{index}", call["function"]["name"], valid))
    except (KeyError, TypeError) as error:
        raise LLMError("the LLM sent an unexpected response") from error
    return LLMResponse(
        content=message.get("content") or "",
        tool_calls=calls,
        input_tokens=data.get("prompt_eval_count") or 0,
        output_tokens=data.get("eval_count") or 0,
    )
