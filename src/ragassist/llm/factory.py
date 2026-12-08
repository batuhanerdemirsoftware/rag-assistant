"""Build the configured provider."""

from __future__ import annotations

from ragassist.config import Settings
from ragassist.llm.base import Provider
from ragassist.llm.gemini import GeminiProvider
from ragassist.llm.mock import MockProvider


def build_provider(settings: Settings) -> Provider:
    """Return the provider selected by `LLM_PROVIDER` (default: the offline mock)."""
    if settings.llm_provider == "gemini":
        return GeminiProvider(
            api_key=settings.gemini_api_key.get_secret_value(),
            model=settings.gemini_model,
            base_url=settings.gemini_base_url,
            timeout=settings.llm_timeout_seconds,
        )
    return MockProvider()
