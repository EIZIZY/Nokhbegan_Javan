from __future__ import annotations

from src.agents.base import BaseAgent
from src.platform.models import AgentContext, AgentResult, ItemRecord, ItemRejectionError


class PublishAgent(BaseAgent):
    """Enforces human approval and atomically writes final UTF-8 post files."""

    name = "publish"
    description = "راستی‌آزمایی تأیید انسانی و نوشتن فایل متنی خروجی نهایی"

    def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
        ctx.approval_gate.assert_approved(item.item_key)

        final_text = str(
            item.payload.get("final_text")
            or item.payload.get("normalized_text")
            or item.payload.get("body")
            or item.payload.get("text")
            or ""
        ).strip()

        if not final_text:
            raise ItemRejectionError(
                "empty_final_text",
                "متن نهایی برای انتشار خالی است",
            )

        target_path = ctx.output_dir / f"{item.source_id}-{item.source_item_id}.txt"
        ctx.storage.atomic_write_text(target_path, f"{final_text}\n")

        return AgentResult(
            outcome="ok",
            payload={"published_path": str(target_path)},
            output_path=str(target_path),
        )
