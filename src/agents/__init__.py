from __future__ import annotations

from src.agents.base import BaseAgent
from src.agents.deduplicate import DeduplicateAgent
from src.agents.format_post import FormatPostAgent
from src.agents.ingest_rss import IngestRSSAgent
from src.agents.ingest_telegram import IngestTelegramAgent
from src.agents.normalize_text import NormalizeTextAgent
from src.agents.publish import PublishAgent
from src.agents.strip_html import StripHTMLAgent
from src.agents.validate_source import ValidateSourceAgent
from src.platform.registry import AgentRegistry

__all__ = [
    "BaseAgent",
    "IngestTelegramAgent",
    "ValidateSourceAgent",
    "IngestRSSAgent",
    "StripHTMLAgent",
    "NormalizeTextAgent",
    "DeduplicateAgent",
    "FormatPostAgent",
    "PublishAgent",
    "register_builtin_agents",
]


def register_builtin_agents(registry: AgentRegistry) -> AgentRegistry:
    """Register all 8 built-in pipeline agents on ``registry`` and return it."""
    for agent in (
        IngestTelegramAgent(),
        ValidateSourceAgent(),
        IngestRSSAgent(),
        StripHTMLAgent(),
        NormalizeTextAgent(),
        DeduplicateAgent(),
        FormatPostAgent(),
        PublishAgent(),
    ):
        registry.register(agent)
    return registry
