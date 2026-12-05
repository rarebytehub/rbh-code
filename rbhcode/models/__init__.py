
from __future__ import annotations

from urllib.parse import urlparse

from rbhcode.config import Config, ConfigError, ProviderConfig, qualify_model
from rbhcode.models.anthropic import AnthropicProvider
from rbhcode.models.gemini import GeminiProvider
from rbhcode.models.base import (
    Message,
    Provider,
    ProviderError,
    ServerSearch,
    StreamEnd,
    StreamEvent,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)
from rbhcode.models.openai_compat import OpenAICompatProvider
from rbhcode.models.unset import NO_MODEL_ID, UnsetProvider

PROVIDER_TYPES: dict[str, type[Provider]] = {
    "anthropic": AnthropicProvider,
    "openai": OpenAICompatProvider,
    "gemini": GeminiProvider,
}


def provider_class(pc: ProviderConfig) -> type[Provider] | None:
    if pc.type == "openai" and not pc.extra_body and urlparse(pc.base_url).hostname == "generativelanguage.googleapis.com":
        return GeminiProvider
    return PROVIDER_TYPES.get(pc.type)


def use_native_web_search(mode: str, pc: ProviderConfig) -> bool:
    if pc.type != "anthropic" or mode == "off":
        return False
    return mode == "on" or urlparse(pc.base_url).hostname == "api.anthropic.com"


def create_provider(model: str | None, config: Config) -> Provider:
    if model is None or model == NO_MODEL_ID:
        return UnsetProvider()
    provider_name, _, model_name = qualify_model(model, config.providers).partition("/")
    if not model_name:
        raise ConfigError(f"Model name missing in '{model}'")
    pc = config.providers[provider_name]
    cls = provider_class(pc)
    if cls is None:
        raise ConfigError(f"Unsupported provider type '{pc.type}'")
    return cls(pc, model_name, max_tokens=config.max_tokens, temperature=config.temperature, timeout=pc.timeout,
               native_web_search=use_native_web_search(config.native_web_search, pc),
               reasoning_effort=config.reasoning_effort)


__all__ = [
    "Message",
    "Provider",
    "ProviderError",
    "ServerSearch",
    "StreamEnd",
    "StreamEvent",
    "TextDelta",
    "ToolCall",
    "ToolSpec",
    "Usage",
    "create_provider",
    "PROVIDER_TYPES",
    "NO_MODEL_ID",
    "UnsetProvider",
    "provider_class",
]
