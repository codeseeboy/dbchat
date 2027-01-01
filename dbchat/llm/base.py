"""The LLM interface. The agent uses only these types, never a provider's own."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from dbchat.config import LLMConfig


class LLMError(Exception):
    pass


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | None  # None when the model sent invalid JSON


@dataclass
class Message:
    role: str  # system, user, assistant or tool
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)  # assistant only
    tool_call_id: str | None = None  # tool only
    raw: Any = None  # assistant only: LLMResponse.raw, for the adapter that made it


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    raw: Any = None  # what the provider wants back unchanged in the next step


class LLM(ABC):
    def __init__(self, config: LLMConfig):
        self.config = config

    @abstractmethod
    def complete(
        self, messages: list[Message], tools: list[ToolSpec], allow_tool_calls: bool = True
    ) -> LLMResponse:
        """Get the next message. Raises LLMError."""

    def close(self) -> None:
        pass
