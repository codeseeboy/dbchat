from dbchat.config import ConfigError, LLMConfig
from dbchat.llm.anthropic import AnthropicLLM
from dbchat.llm.base import LLM
from dbchat.llm.ollama import OllamaLLM
from dbchat.llm.openai_compatible import OpenAICompatibleLLM

PROVIDERS: dict[str, type[LLM]] = {
    "openai_compatible": OpenAICompatibleLLM,
    "ollama": OllamaLLM,
    "anthropic": AnthropicLLM,
}


def create_llm(config: LLMConfig) -> LLM:
    if config.provider not in PROVIDERS:
        raise ConfigError(f"unknown LLM provider '{config.provider}', use one of {list(PROVIDERS)}")
    return PROVIDERS[config.provider](config)
