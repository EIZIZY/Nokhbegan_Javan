from __future__ import annotations

from src.agents.base import BaseAgent
from src.platform.models import AgentContext, AgentResult, ItemRecord, ItemRejectionError


def _extract_link(item: ItemRecord) -> str:
    direct = str(item.payload.get("link") or "").strip()
    if direct:
        return direct
    links = item.payload.get("links")
    if isinstance(links, list):
        for entry in links:
            candidate = str(entry or "").strip()
            if candidate:
                return candidate
    return ""


class FormatPostAgent(BaseAgent):
    """Formats clean posts with token-optimization short-circuiting."""

    name = "format_post"
    description = "قالب‌بندی پست آماده انتشار با بهینه‌سازی مصرف توکن"

    def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
        summarize_threshold = int(ctx.stage_config.get("summarize_threshold", 280))
        max_output_chars = int(ctx.stage_config.get("max_output_chars", 320))
        include_title = bool(ctx.stage_config.get("include_title", False))

        title = str(item.payload.get("title") or "").strip()
        body = str(
            item.payload.get("normalized_text")
            or item.payload.get("body")
            or item.payload.get("text")
            or ""
        ).strip()
        clean_text = body or title

        if not clean_text:
            raise ItemRejectionError(
                "empty_text",
                "متنی برای قالب‌بندی پست وجود ندارد",
            )

        if len(clean_text) > summarize_threshold:
            formatted_body = ctx.llm_client.summarize_for_post(
                clean_text,
                max_chars=max_output_chars,
            ).strip()
            used_llm = True
            if not formatted_body:
                formatted_body = clean_text[:max_output_chars].strip()
        else:
            formatted_body = clean_text
            used_llm = False

        sections: list[str] = []
        if include_title and title and body and not formatted_body.startswith(title):
            sections.append(title)
        sections.append(formatted_body)

        final_text = "\n\n".join(sections).strip()

        link = _extract_link(item)
        if link and link not in final_text:
            final_text = f"{final_text}\n\n{link}"

        return AgentResult(
            outcome="ok",
            payload={
                "final_text": final_text,
                "used_llm": used_llm,
            },
        )
