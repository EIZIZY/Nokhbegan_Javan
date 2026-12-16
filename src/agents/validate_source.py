from __future__ import annotations

import re

from src.agents.base import BaseAgent
from src.platform.models import AgentContext, AgentResult, ItemRecord, ItemRejectionError

_ARABIC_TO_PERSIAN_MAP = str.maketrans({
    "\u064a": "\u06cc",  # Arabic Yeh -> Persian Yeh
    "\u0649": "\u06cc",  # Alef Maksura -> Persian Yeh
    "\u0643": "\u06a9",  # Arabic Kaf -> Persian Kaf
})
_WHITESPACE_RE = re.compile(r"\s+")


def _normalize_reference(value: str) -> str:
    """Normalize Arabic/Persian character variants and whitespace for comparison."""
    translated = value.translate(_ARABIC_TO_PERSIAN_MAP)
    return _WHITESPACE_RE.sub(" ", translated).strip()


class ValidateSourceAgent(BaseAgent):
    """Validates item source reference against stage-configured allowlist."""

    name = "validate_source"
    description = "بررسی اعتبار مرجع پیام در برابر فهرست مجاز پیکربندی"

    def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
        raw_allowed = ctx.stage_config.get("allowed_references", [])
        if not isinstance(raw_allowed, list):
            raise ValueError("stage_config['allowed_references'] must be a list of strings.")

        allowed_normalized = {
            _normalize_reference(str(entry))
            for entry in raw_allowed
            if isinstance(entry, str) and entry.strip()
        }

        raw_reference = str(item.payload.get("reference") or "").strip()
        normalized_reference = _normalize_reference(raw_reference)

        if not normalized_reference or normalized_reference not in allowed_normalized:
            display_ref = raw_reference or "نامشخص"
            raise ItemRejectionError("untrusted_source", f"مرجع نامعتبر: {display_ref}")

        return AgentResult(
            outcome="ok",
            payload={"validated_reference": raw_reference},
        )
