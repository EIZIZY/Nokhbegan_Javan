from __future__ import annotations

import json
import re
from typing import Any

from src.agents.base import BaseAgent
from src.config_loader import SourceConfig
from src.platform.models import AgentContext, ItemRejectionError, SourceItemDraft

_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+")
_TRAILING_URL_PUNCT = ".,;:!?،؛»)"


def _flatten_message_text(raw_text: Any) -> tuple[str, list[str]]:
    """Flatten Telegram string or mixed entity-list ``text`` and extract links."""
    links: list[str] = []
    seen_links: set[str] = set()

    def _record_link(candidate: str) -> None:
        cleaned = candidate.strip().rstrip(_TRAILING_URL_PUNCT)
        if cleaned.startswith(("http://", "https://")) and cleaned not in seen_links:
            seen_links.add(cleaned)
            links.append(cleaned)

    if isinstance(raw_text, str):
        for match in _URL_RE.findall(raw_text):
            _record_link(match)
        return raw_text, links

    if isinstance(raw_text, list):
        chunks: list[str] = []
        for part in raw_text:
            if isinstance(part, str):
                chunks.append(part)
                for match in _URL_RE.findall(part):
                    _record_link(match)
            elif isinstance(part, dict):
                part_text = str(part.get("text") or "")
                part_type = str(part.get("type") or "")
                href = part.get("href")
                if isinstance(href, str) and href.strip():
                    _record_link(href)
                if part_type in {"link", "text_link"} or part_text.strip().startswith(
                    ("http://", "https://")
                ):
                    _record_link(part_text)
                if part_type == "text_link" and isinstance(href, str) and href.strip():
                    clean_href = href.strip()
                    if clean_href not in part_text:
                        chunks.append(f"{part_text} ({clean_href})" if part_text else clean_href)
                    else:
                        chunks.append(part_text)
                else:
                    chunks.append(part_text)
                for match in _URL_RE.findall(part_text):
                    _record_link(match)
        return "".join(chunks), links

    if raw_text is None:
        return "", []
    text_val = str(raw_text)
    for match in _URL_RE.findall(text_val):
        _record_link(match)
    return text_val, links


class IngestTelegramAgent(BaseAgent):
    """Ingests Telegram channel JSON export files into item drafts."""

    name = "ingest_telegram"
    description = "دریافت و استخراج پیام‌ها و پیوندها از فایل خروجی JSON کانال"
    is_source_agent = True

    def ingest_source(self, source: SourceConfig, ctx: AgentContext) -> list[SourceItemDraft]:
        raw_content = source.path.read_text(encoding="utf-8")
        data = json.loads(raw_content)
        if not isinstance(data, dict):
            raise ValueError(f"Telegram export '{source.path.name}' must be a JSON object.")

        channel_name = str(data.get("name") or "").strip()
        channel_id = str(data.get("id") if data.get("id") is not None else source.id)
        messages = data.get("messages")
        if not isinstance(messages, list):
            raise ValueError(f"Telegram export '{source.path.name}' is missing 'messages' list.")

        drafts: list[SourceItemDraft] = []
        for idx, msg in enumerate(messages):
            if not isinstance(msg, dict):
                drafts.append(
                    SourceItemDraft(
                        source_id=source.id,
                        source_item_id=f"malformed-{idx}",
                        payload={"channel_id": channel_id, "channel_name": channel_name},
                        rejection=ItemRejectionError(
                            "malformed_entry",
                            "ساختار پیام تلگرام نامعتبر است",
                        ),
                    )
                )
                continue

            raw_msg_id = msg.get("id")
            if raw_msg_id is None or str(raw_msg_id).strip() == "":
                drafts.append(
                    SourceItemDraft(
                        source_id=source.id,
                        source_item_id=f"missing-id-{idx}",
                        payload={"channel_id": channel_id, "channel_name": channel_name},
                        rejection=ItemRejectionError(
                            "missing_item_id",
                            "شناسه پیام در فایل تلگرام موجود نیست",
                        ),
                    )
                )
                continue

            source_item_id = str(raw_msg_id).strip()
            flat_text, links = _flatten_message_text(msg.get("text"))

            raw_forward = msg.get("forwarded_from")
            forwarded_from = (
                raw_forward.strip() if isinstance(raw_forward, str) and raw_forward.strip() else None
            )
            reference = forwarded_from if forwarded_from is not None else channel_name

            payload: dict[str, Any] = {
                "channel_id": channel_id,
                "channel_name": channel_name,
                "message_id": source_item_id,
                "forwarded_from": forwarded_from,
                "reference": reference,
                "raw_text": flat_text,
                "text": flat_text,
                "body": flat_text,
                "links": links,
            }
            if links:
                payload["link"] = links[0]

            if not flat_text.strip():
                drafts.append(
                    SourceItemDraft(
                        source_id=source.id,
                        source_item_id=source_item_id,
                        payload=payload,
                        rejection=ItemRejectionError(
                            "empty_text",
                            "پیام فاقد متن قابل انتشار است",
                        ),
                    )
                )
                continue

            drafts.append(
                SourceItemDraft(
                    source_id=source.id,
                    source_item_id=source_item_id,
                    payload=payload,
                )
            )

        return drafts
