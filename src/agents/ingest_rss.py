from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from typing import Any

from src.agents.base import BaseAgent
from src.config_loader import SourceConfig
from src.platform.models import AgentContext, ItemRejectionError, SourceItemDraft

_NEWS_ID_RE = re.compile(r"/news/(\d+)")
_LONG_DIGITS_ID_RE = re.compile(r"/(\d{5,})")


def _local_name(tag: str) -> str:
    """Return XML local tag name without namespace prefix."""
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _find_child_text(entry: ET.Element, *names: str) -> str:
    """Return stripped text of the first matching direct child tag."""
    target_names = set(names)
    for child in entry:
        if _local_name(child.tag) in target_names:
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


def _extract_atom_or_rss_link(entry: ET.Element) -> str:
    """Extract link URL from RSS <link> text or Atom <link href='...'>."""
    fallback_href = ""
    for child in entry:
        if _local_name(child.tag) != "link":
            continue
        text = (child.text or "").strip()
        if text:
            return text
        href = (child.attrib.get("href") or "").strip()
        if href:
            rel = (child.attrib.get("rel") or "alternate").strip().lower()
            if rel == "alternate":
                return href
            if not fallback_href:
                fallback_href = href
    return fallback_href


def _extract_source_item_id(link: str, guid: str) -> str | None:
    """Extract deterministic article ID from link/guid or hash fallback."""
    for candidate in (link, guid):
        if not candidate:
            continue
        news_match = _NEWS_ID_RE.search(candidate)
        if news_match:
            return news_match.group(1)
        digits_match = _LONG_DIGITS_ID_RE.search(candidate)
        if digits_match:
            return digits_match.group(1)

    seed = guid or link
    if not seed:
        return None
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


class IngestRSSAgent(BaseAgent):
    """Parses locally archived RSS 2.0 or Atom XML feeds into item drafts."""

    name = "ingest_rss"
    description = "خواندن و پارس خوراک خبری RSS/Atom و استخراج شناسه یکتا"
    is_source_agent = True

    def ingest_source(self, source: SourceConfig, ctx: AgentContext) -> list[SourceItemDraft]:
        raw_xml = source.path.read_text(encoding="utf-8")
        root = ET.fromstring(raw_xml)

        entries: list[ET.Element] = []
        root_local = _local_name(root.tag).lower()
        if root_local == "rss":
            for child in root:
                if _local_name(child.tag).lower() == "channel":
                    entries.extend(
                        sub for sub in child if _local_name(sub.tag).lower() == "item"
                    )
        if not entries:
            entries = [
                elem
                for elem in root.iter()
                if _local_name(elem.tag).lower() in {"item", "entry"}
            ]

        drafts: list[SourceItemDraft] = []
        for idx, entry in enumerate(entries):
            title = _find_child_text(entry, "title")
            raw_text = _find_child_text(entry, "description", "summary", "content", "encoded")
            link = _extract_atom_or_rss_link(entry)
            guid = _find_child_text(entry, "guid", "id")

            has_any_child = len(list(entry)) > 0
            if not has_any_child:
                drafts.append(
                    SourceItemDraft(
                        source_id=source.id,
                        source_item_id=f"malformed-{idx}",
                        payload={"title": "", "raw_text": "", "body": "", "link": ""},
                        rejection=ItemRejectionError(
                            "malformed_entry",
                            "ساختار خبر در خوراک XML ناقص یا غیرقابل خواندن است",
                        ),
                    )
                )
                continue

            item_id = _extract_source_item_id(link, guid)
            if item_id is None:
                fallback_seed = f"{idx}:{title}:{raw_text}"
                synthetic_id = f"missing-{hashlib.sha256(fallback_seed.encode('utf-8')).hexdigest()[:10]}"
                drafts.append(
                    SourceItemDraft(
                        source_id=source.id,
                        source_item_id=synthetic_id,
                        payload={
                            "title": title,
                            "raw_text": raw_text,
                            "body": raw_text,
                            "link": link,
                            "guid": guid,
                        },
                        rejection=ItemRejectionError(
                            "missing_item_id",
                            "شناسه یکتا یا پیوند خبر در خوراک یافت نشد",
                        ),
                    )
                )
                continue

            payload: dict[str, Any] = {
                "title": title,
                "raw_text": raw_text,
                "body": raw_text,
                "link": link,
                "guid": guid,
            }

            if not title and not raw_text:
                drafts.append(
                    SourceItemDraft(
                        source_id=source.id,
                        source_item_id=item_id,
                        payload=payload,
                        rejection=ItemRejectionError(
                            "empty_text",
                            "عنوان و متن خبر در خوراک خالی است",
                        ),
                    )
                )
                continue

            drafts.append(
                SourceItemDraft(
                    source_id=source.id,
                    source_item_id=item_id,
                    payload=payload,
                )
            )

        return drafts
