"""What the HTTP adapters share: the API key, retries and errors."""

import logging
import time
from typing import Any

import httpx

from dbchat.config import ConfigError, LLMConfig, require_env
from dbchat.llm.base import LLM, LLMError, ToolSpec

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 4
MAX_WAIT_SECONDS = 30


class HttpLLM(LLM):
    def __init__(self, config: LLMConfig, transport: httpx.BaseTransport | None = None):
        super().__init__(config)
        if not config.base_url:
            raise ConfigError(f"llm.base_url is required for {config.provider}")
        self._base_url = config.base_url.rstrip("/")
        self._http = httpx.Client(timeout=config.timeout_seconds, transport=transport)

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        headers = {}
        if self.config.api_key_env:
            try:
                headers["Authorization"] = f"Bearer {require_env(self.config.api_key_env)}"
            except ConfigError as error:
                raise LLMError(str(error)) from error

        problem = ""
        for attempt in range(MAX_ATTEMPTS):
            wait = 2.0**attempt
            try:
                response = self._http.post(self._base_url + path, json=body, headers=headers)
            except httpx.TransportError as error:
                problem = f"cannot reach the LLM: {type(error).__name__}"
            else:
                if response.is_success:
                    try:
                        return response.json()
                    except ValueError as error:
                        raise LLMError("the LLM sent an invalid response") from error
                problem = f"HTTP {response.status_code}: {response.text[:300]}"
                # Groq answers 400 tool_use_failed when the model writes a broken tool
                # call. Asking again usually works.
                retry = response.status_code == 429 or response.status_code >= 500
                if not retry and "tool_use_failed" not in response.text:
                    break
                try:
                    wait = float(response.headers.get("retry-after", wait))
                except ValueError:
                    pass
            if attempt == MAX_ATTEMPTS - 1 or wait > MAX_WAIT_SECONDS:
                break
            log.warning("LLM call failed (%s), trying again in %.0f s", problem, wait)
            time.sleep(max(wait, 0))
        raise LLMError(problem)

    def close(self) -> None:
        self._http.close()


def encode_tool(tool: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
    }
