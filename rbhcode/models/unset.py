
from __future__ import annotations

from typing import Iterator

from rbhcode.config import ProviderConfig
from rbhcode.models.base import Message, Provider, ProviderError, StreamEvent, ToolSpec

NO_MODEL_ID = "no model"
NO_MODEL_HINT = (
    "No model is set up yet. Add a provider (rbhcode provider add, F4 in the full-screen UI, or the "
    "providers panel in the browser), then pick a model with /model."
)


class UnsetProvider(Provider):
    def __init__(self) -> None:
        super().__init__(ProviderConfig(name=NO_MODEL_ID, type="openai", base_url="http://localhost"), "")

    @property
    def id(self) -> str:
        return NO_MODEL_ID

    def stream(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> Iterator[StreamEvent]:
        raise ProviderError(NO_MODEL_HINT)
