from __future__ import annotations

import html
import re

from src.agents.base import BaseAgent
from src.platform.models import AgentContext, AgentResult, ItemRecord, ItemRejectionError

_SCRIPT_STYLE_RE = re.compile(
    r"<\s*(script|style)\b[^>]*>.*?<\s*/\s*\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_BLOCK_TAG_RE = re.compile(r"</?(?:br|p|div|li|tr|h[1-6]|blockquote)\b[^>]*>", re.IGNORECASE)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_LEFTOVER_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]+);")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACE_RUN_RE = re.compile(r"[ \t\u00a0]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


def _clean_html_text(raw: str) -> str:
    """Strip scripts, styles, tags, and HTML entities while keeping readable line breaks."""
    if not raw:
        return ""
    cleaned = _SCRIPT_STYLE_RE.sub(" ", raw)
    cleaned = _COMMENT_RE.sub(" ", cleaned)
    cleaned = _BLOCK_TAG_RE.sub("\n", cleaned)
    cleaned = _ANY_TAG_RE.sub(" ", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = _ANY_TAG_RE.sub(" ", cleaned)
    cleaned = _LEFTOVER_ENTITY_RE.sub(" ", cleaned)
    cleaned = _CONTROL_CHAR_RE.sub("", cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")

    lines = [_SPACE_RUN_RE.sub(" ", line).strip() for line in cleaned.split("\n")]
    joined = "\n".join(lines)
    joined = _MULTI_NEWLINE_RE.sub("\n\n", joined)
    return joined.strip()


class StripHTMLAgent(BaseAgent):
    """Cleans HTML markup, scripts, and entities from title and body fields."""

    name = "strip_html"
    description = "حذف تگ‌ها، اسکریپت‌ها و کدهای HTML از عنوان و متن خبر"

    def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
        raw_title = str(item.payload.get("title") or "")
        raw_body = str(
            item.payload.get("body")
            or item.payload.get("raw_text")
            or item.payload.get("text")
            or ""
        )

        title = _clean_html_text(raw_title)
        body = _clean_html_text(raw_body)

        if not title and not body:
            raise ItemRejectionError(
                "empty_after_html_strip",
                "پس از پاک‌سازی HTML هیچ متن معتبری باقی نماند",
            )

        return AgentResult(
            outcome="ok",
            payload={
                "title": title,
                "body": body,
                "text": body or title,
            },
        )
