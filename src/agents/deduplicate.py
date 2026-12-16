from __future__ import annotations

import hashlib
import re
from typing import Any

from src.agents.base import BaseAgent
from src.platform.models import AgentContext, AgentResult, ItemRecord

_CANONICAL_TRANSLATION = str.maketrans({
    "\u064a": "\u06cc",
    "\u0649": "\u06cc",
    "\u0643": "\u06a9",
    "\u200c": " ",
    "۰": "0",
    "۱": "1",
    "۲": "2",
    "۳": "3",
    "۴": "4",
    "۵": "5",
    "۶": "6",
    "۷": "7",
    "۸": "8",
    "۹": "9",
    "٠": "0",
    "١": "1",
    "٢": "2",
    "٣": "3",
    "٤": "4",
    "٥": "5",
    "٦": "6",
    "٧": "7",
    "٨": "8",
    "٩": "9",
})
_NON_WORD_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")


def _canonical_tokens_from_text(text: str) -> list[str]:
    """Produce normalized word tokens for canonical hashing and Jaccard similarity."""
    translated = text.translate(_CANONICAL_TRANSLATION).lower()
    without_punct = _NON_WORD_RE.sub(" ", translated)
    collapsed = _WHITESPACE_RE.sub(" ", without_punct).strip()
    if not collapsed:
        return []
    return collapsed.split(" ")


def _extract_dedup_text(payload: dict[str, Any]) -> str:
    title = str(payload.get("title") or "").strip()
    body = str(
        payload.get("normalized_text")
        or payload.get("body")
        or payload.get("text")
        or payload.get("raw_text")
        or ""
    ).strip()
    if title and body and title != body:
        return f"{title} {body}"
    return body or title


def _compute_hash(tokens: list[str]) -> str:
    canonical = " ".join(tokens)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _jaccard_similarity(tokens_a: set[str], tokens_b: set[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    union_size = len(tokens_a | tokens_b)
    if union_size == 0:
        return 0.0
    return len(tokens_a & tokens_b) / union_size


class DeduplicateAgent(BaseAgent):
    """Detects exact and near-duplicate items within the same project."""

    name = "deduplicate"
    description = "تشخیص اقلام تکراری و شبه‌تکراری بر پایه هش محتوایی و ژاکارد"

    def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
        threshold = float(ctx.stage_config.get("similarity_threshold", 0.88))

        item_text = _extract_dedup_text(item.payload)
        tokens = _canonical_tokens_from_text(item_text)
        canonical_str = " ".join(tokens)
        content_hash = _compute_hash(tokens)
        token_set = set(tokens)

        candidates = ctx.storage.list_dedup_candidates(
            ctx.project,
            exclude_item_key=item.item_key,
        )

        for candidate in candidates:
            if candidate.content_hash == content_hash:
                return AgentResult(
                    outcome="duplicate",
                    payload={"canonical_text": canonical_str},
                    content_hash=content_hash,
                    duplicate_of=candidate.item_key,
                )

        for candidate in candidates:
            cand_canonical = str(candidate.payload.get("canonical_text") or "").strip()
            if cand_canonical:
                cand_tokens = set(cand_canonical.split(" "))
            else:
                cand_tokens = set(_canonical_tokens_from_text(_extract_dedup_text(candidate.payload)))

            similarity = _jaccard_similarity(token_set, cand_tokens)
            if similarity >= threshold:
                return AgentResult(
                    outcome="duplicate",
                    payload={
                        "canonical_text": canonical_str,
                        "similarity": round(similarity, 4),
                    },
                    content_hash=content_hash,
                    duplicate_of=candidate.item_key,
                )

        return AgentResult(
            outcome="ok",
            payload={"canonical_text": canonical_str},
            content_hash=content_hash,
        )
