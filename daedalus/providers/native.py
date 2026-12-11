"""The stand-in a native provider has in the registry.

A chat on ``native-claude``, ``native-codex`` or ``native-agy`` runs whole turns through that vendor's
own client (:mod:`daedalus.native`); there is no endpoint to send one model request to. The registry
still needs an adapter for it, because the model picker, the cost rules and the fallback chain all
walk the registry by provider id. This is that adapter: it knows its endpoint and refuses every single
request, so a helper call that lands on a native model (a title, a summary, the action review) fails
at once with a sentence that says why, and its caller moves to the next model it has.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
from protocore.contracts.llm import (
    LLMProviderError,
    LLMRequest,
    LLMResponse,
    ProviderDelta,
    ProviderFailure,
    ProviderFailureReason,
)

from daedalus.config import native_vendor
from daedalus.providers.openai_compat import OpenAICompatibleProvider

NATIVE_SCHEME = "native://"
"""What a native provider's ``base_url`` reads as: an address nothing can be sent to, on purpose."""


class NativeProvider(OpenAICompatibleProvider):
    """A native provider's place in the registry: its endpoint, and a refusal of every request."""

    @property
    def vendor(self) -> str:
        return native_vendor(self.endpoint.id)

    def _refusal(self) -> LLMProviderError:
        # Not retryable: the same request a second later meets the same wall, and a retry only delays
        # the fallback to a model that can answer one request.
        return LLMProviderError(
            f"{self.endpoint.id}: this model runs through the vendor's own client, which takes whole turns and no single request",
            classified=ProviderFailure(reason=ProviderFailureReason.format_error, retryable=False),
        )

    async def stream_with_tools(self, request: LLMRequest) -> AsyncIterator[ProviderDelta]:
        raise self._refusal()
        yield  # pragma: no cover — makes this an async generator, as the core iterates it

    async def complete_structured(self, request: LLMRequest, response_schema: dict[str, Any]) -> LLMResponse:
        raise self._refusal()

    async def complete_text(self, request: LLMRequest) -> LLMResponse:
        raise self._refusal()

    async def probe_models(self, timeout: httpx.Timeout) -> httpx.Response:
        """There is no listing to read: whether the client is there and signed in is the native status's to say."""
        return httpx.Response(200, json={"data": []}, request=httpx.Request("GET", self.endpoint.base_url))


__all__ = ["NATIVE_SCHEME", "NativeProvider"]
