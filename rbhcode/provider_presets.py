
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    blurb: str
    name: str
    type: str
    base_url: str
    key_env: str = ""
    local: bool = False
    default_model: str = ""


PRESETS: list[Preset] = [
    Preset("ollama", "Ollama", "Your own Ollama server, this machine or another one", "ollama", "openai",
           "http://localhost:11434/v1", local=True),
    Preset("lmstudio", "LM Studio", "LM Studio's local server", "lmstudio", "openai",
           "http://localhost:1234/v1", local=True),
    Preset("vllm", "vLLM", "A vLLM server", "vllm", "openai", "http://localhost:8000/v1", local=True),
    Preset("llamacpp", "llama.cpp", "llama-server from llama.cpp", "llamacpp", "openai",
           "http://localhost:8080/v1", local=True),
    Preset("together", "Together AI", "Hosted open models", "together", "openai",
           "https://api.together.xyz/v1", key_env="TOGETHER_API_KEY"),
    Preset("fireworks", "Fireworks AI", "Hosted open models", "fireworks", "openai",
           "https://api.fireworks.ai/inference/v1", key_env="FIREWORKS_API_KEY"),
    Preset("cerebras", "Cerebras", "Very fast hosted inference", "cerebras", "openai",
           "https://api.cerebras.ai/v1", key_env="CEREBRAS_API_KEY"),
    Preset("nvidia", "NVIDIA NIM", "NVIDIA's hosted API catalog", "nvidia", "openai",
           "https://integrate.api.nvidia.com/v1", key_env="NVIDIA_API_KEY"),
    Preset("openai-compatible", "Other OpenAI-compatible URL",
           "LiteLLM, a company gateway, any OpenAI-style API", "custom-server", "openai",
           ""),
    Preset("anthropic-compatible", "Other Anthropic-compatible URL",
           "A gateway or proxy for the Anthropic Messages API", "custom-claude", "anthropic", ""),
]


def suggest_name(base: str, taken: set[str] | dict) -> str:
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"
