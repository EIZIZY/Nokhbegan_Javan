from __future__ import annotations

import re

from src.agents.base import BaseAgent
from src.platform.models import AgentContext, AgentResult, ItemRecord, ItemRejectionError

_ARABIC_TO_PERSIAN_MAP = str.maketrans({
    "\u064a": "\u06cc",  # Arabic Yeh -> Persian Yeh
    "\u0649": "\u06cc",  # Alef Maksura -> Persian Yeh
    "\u0643": "\u06a9",  # Arabic Kaf -> Persian Kaf
})

_INVISIBLE_NOISE_RE = re.compile(r"[\ufeff\u200b\xad]")
_MULTI_ZWNJ_RE = re.compile(r"\u200c{2,}")
_ZWNJ_SPACE_RE = re.compile(r"(?:\s+\u200c+|\u200c+\s+)")
_HSPACE_RE = re.compile(r"[ \t\u00a0]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")

_SIGNATURE_LINE_PATTERNS = (
    re.compile(r"🆔"),
    re.compile(r"^@[A-Za-z0-9_]{3,}$"),
    re.compile(r"^(?:عضویت(?:\s+در\s+کانال)?|کانال|منبع|لینک\s+کانال)\s*[:：]?\s*(?:@\S+|https?://\S+)$"),
)


def _is_signature_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    return any(pattern.search(stripped) for pattern in _SIGNATURE_LINE_PATTERNS)


def _normalize_persian_text(text: str, *, strip_signatures: bool) -> str:
    """Normalize Persian/Arabic characters, ZWNJ, whitespace, and optional trailing signatures."""
    if not text:
        return ""

    normalized = text.translate(_ARABIC_TO_PERSIAN_MAP)
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _INVISIBLE_NOISE_RE.sub("", normalized)
    normalized = _MULTI_ZWNJ_RE.sub("\u200c", normalized)
    normalized = _ZWNJ_SPACE_RE.sub(" ", normalized)

    lines = [
        _HSPACE_RE.sub(" ", line).strip().strip("\u200c").strip()
        for line in normalized.split("\n")
    ]

    if strip_signatures:
        while lines and (not lines[-1] or _is_signature_line(lines[-1])):
            lines.pop()

    collapsed = "\n".join(lines)
    collapsed = _MULTI_NEWLINE_RE.sub("\n\n", collapsed)
    return collapsed.strip()


class NormalizeTextAgent(BaseAgent):
    """Normalizes Persian text, ZWNJ, whitespace, and optional channel signatures."""

    name = "normalize_text"
    description = "یکدست‌سازی حروف فارسی، نیم‌فاصله، فاصله‌ها و امضای پایانی"

    def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
        strip_signatures = bool(ctx.stage_config.get("strip_channel_signatures", False))

        raw_title = str(item.payload.get("title") or "")
        raw_body = str(
            item.payload.get("body")
            or item.payload.get("text")
            or item.payload.get("raw_text")
            or ""
        )

        clean_title = _normalize_persian_text(raw_title, strip_signatures=False)
        clean_body = _normalize_persian_text(raw_body, strip_signatures=strip_signatures)

        if not clean_title and not clean_body:
            raise ItemRejectionError(
                "empty_after_normalize",
                "متن پس از نرمال‌سازی خالی است",
            )

        primary = clean_body or clean_title
        return AgentResult(
            outcome="ok",
            payload={
                "title": clean_title,
                "body": clean_body,
                "normalized_text": primary,
                "text": primary,
            },
        )
