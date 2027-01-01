"""The agent loop: the LLM asks for tools until it can answer."""

from dataclasses import dataclass
from datetime import date

from dbchat.agent.prompts import system_prompt
from dbchat.agent.tools import Toolbox
from dbchat.llm.base import LLM, LLMError, Message


@dataclass
class AgentAnswer:
    text: str
    llm_calls: int
    input_tokens: int
    output_tokens: int


def run_agent(
    llm: LLM, toolbox: Toolbox, history: list[Message], question: str, max_steps: int
) -> AgentAnswer:
    messages = [
        Message("system", system_prompt(date.today())),
        *history,
        Message("user", question),
    ]
    tools = toolbox.specs()
    input_tokens = output_tokens = 0

    for step in range(1, max_steps + 1):
        last = step == max_steps
        if last:
            messages.append(
                Message("user", "You have no tool calls left. Answer from what you have found.")
            )
        response = llm.complete(messages, tools, allow_tool_calls=not last)
        input_tokens += response.input_tokens
        output_tokens += response.output_tokens

        if response.tool_calls and not last:
            messages.append(
                Message("assistant", response.content, response.tool_calls, raw=response.raw)
            )
            for call in response.tool_calls:
                messages.append(Message("tool", toolbox.call(call), tool_call_id=call.id))
        elif response.content.strip():
            return AgentAnswer(response.content.strip(), step, input_tokens, output_tokens)
        else:
            raise LLMError("the LLM returned an empty answer")
    raise AssertionError("unreachable: the last step returns or raises")
