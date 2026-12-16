from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class LLMClient(Protocol):
    """Protocol for text-condensation clients used by formatting stages."""

    def summarize_for_post(self, text: str, max_chars: int = 320) -> str:
        """Condense cleaned post text to at most ``max_chars`` characters."""
        ...
