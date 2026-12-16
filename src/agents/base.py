from __future__ import annotations

from abc import ABC

from src.config_loader import SourceConfig
from src.platform.models import AgentContext, AgentResult, ItemRecord, SourceItemDraft


class BaseAgent(ABC):
    """Base contract for pure pipeline worker agents (zero bookkeeping)."""

    name: str = ""
    description: str = ""
    is_source_agent: bool = False
    max_retries: int | None = None

    def ingest_source(self, source: SourceConfig, ctx: AgentContext) -> list[SourceItemDraft]:
        """Read a configured source and return item drafts (source agents only)."""
        raise NotImplementedError(f"Agent '{self.name}' does not implement ingest_source().")

    def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
        """Transform or validate a single item (item-processing agents only)."""
        raise NotImplementedError(f"Agent '{self.name}' does not implement process_item().")
