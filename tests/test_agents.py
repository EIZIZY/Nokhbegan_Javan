from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from src.agents import register_builtin_agents
from src.agents.deduplicate import DeduplicateAgent
from src.agents.format_post import FormatPostAgent
from src.agents.ingest_rss import IngestRSSAgent
from src.agents.ingest_telegram import IngestTelegramAgent
from src.agents.normalize_text import NormalizeTextAgent
from src.agents.publish import PublishAgent
from src.agents.strip_html import StripHTMLAgent
from src.agents.validate_source import ValidateSourceAgent
from src.config_loader import SourceConfig
from src.llm.deterministic import DeterministicLLM
from src.platform.approval_gate import ApprovalGate
from src.platform.models import (
    AgentContext,
    ApprovalGateError,
    ItemRecord,
    ItemRejectionError,
    ItemStatus,
    utc_now_iso,
)
from src.platform.storage import PlatformStorage


class _SpyLLMClient:
    """Mock LLMClient recording exact call counts and arguments."""

    def __init__(self, response: str = "خلاصه کوتاه و تمیز") -> None:
        self.calls: list[tuple[str, int]] = []
        self.response = response

    def summarize_for_post(self, text: str, max_chars: int = 320) -> str:
        self.calls.append((text, max_chars))
        return self.response[:max_chars]


def _make_item(
    *,
    project: str = "proj_a",
    source_id: str = "src1",
    source_item_id: str = "item1",
    stage: str = "test_stage",
    status: ItemStatus = ItemStatus.PENDING,
    payload: dict[str, Any] | None = None,
    content_hash: str | None = None,
) -> ItemRecord:
    now = utc_now_iso()
    return ItemRecord(
        item_key=f"{project}:{source_id}:{source_item_id}",
        project=project,
        source_id=source_id,
        source_item_id=source_item_id,
        current_stage=stage,
        status=status,
        payload=payload or {},
        content_hash=content_hash,
        duplicate_of=None,
        failed_stage=None,
        failed_bug_signature=None,
        stage_entered_at=now,
        created_at=now,
        updated_at=now,
    )


class TestAgents(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)
        self.storage = PlatformStorage(self.root / "platform.db")
        self.gate = ApprovalGate(self.storage)
        self.output_dir = self.root / "out"
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _ctx(
        self,
        *,
        project: str = "proj_a",
        stage_name: str = "stage",
        stage_config: dict[str, Any] | None = None,
        llm_client: Any | None = None,
    ) -> AgentContext:
        return AgentContext(
            project=project,
            stage_name=stage_name,
            stage_config=stage_config or {},
            output_dir=self.output_dir,
            base_dir=self.root,
            llm_client=llm_client or DeterministicLLM(),
            storage=self.storage,
            approval_gate=self.gate,
        )

    def test_ingest_telegram_string_array_empty_and_reference(self) -> None:
        tg_file = self.root / "channel.json"
        tg_data = {
            "name": "کانال رسمی",
            "id": 1001,
            "messages": [
                {"id": 1, "text": "خبر کوتاه و معتبر"},
                {
                    "id": 2,
                    "forwarded_from": "مرجع دوم",
                    "text": [
                        "متن اطلاعیه: ",
                        {"type": "link", "text": "https://example.org/news/1"},
                    ],
                },
                {"id": 3, "text": ""},
                {"id": 4, "text": "   \n  "},
            ],
        }
        tg_file.write_text(json.dumps(tg_data, ensure_ascii=False), encoding="utf-8")

        agent = IngestTelegramAgent()
        drafts = agent.ingest_source(
            SourceConfig(id="1001", path=tg_file),
            self._ctx(stage_name="ingest"),
        )
        self.assertEqual(len(drafts), 4)

        self.assertIsNone(drafts[0].rejection)
        self.assertEqual(drafts[0].source_item_id, "1")
        self.assertEqual(drafts[0].payload["reference"], "کانال رسمی")
        self.assertEqual(drafts[0].payload["text"], "خبر کوتاه و معتبر")

        self.assertIsNone(drafts[1].rejection)
        self.assertEqual(drafts[1].payload["reference"], "مرجع دوم")
        self.assertIn("https://example.org/news/1", drafts[1].payload["text"])
        self.assertEqual(drafts[1].payload["links"], ["https://example.org/news/1"])
        self.assertEqual(drafts[1].payload["link"], "https://example.org/news/1")

        self.assertIsNotNone(drafts[2].rejection)
        assert drafts[2].rejection is not None
        self.assertEqual(drafts[2].rejection.error_code, "empty_text")

        self.assertIsNotNone(drafts[3].rejection)
        assert drafts[3].rejection is not None
        self.assertEqual(drafts[3].rejection.error_code, "empty_text")

    def test_validate_source_allowed_arabic_normalization_and_untrusted(self) -> None:
        agent = ValidateSourceAgent()
        cfg = {"allowed_references": ["مرکز ارزشیابی آموزش و پرورش"]}

        ok_item = _make_item(payload={"reference": "مرکز ارزشيابي آموزش و پرورش"})
        res = agent.process_item(ok_item, self._ctx(stage_config=cfg))
        self.assertEqual(res.outcome, "ok")

        bad_item = _make_item(payload={"reference": "کانال نامعتبر"})
        with self.assertRaises(ItemRejectionError) as ctx:
            agent.process_item(bad_item, self._ctx(stage_config=cfg))
        self.assertEqual(ctx.exception.error_code, "untrusted_source")

    def test_ingest_rss_ids_and_rejections(self) -> None:
        rss_file = self.root / "feed.xml"
        rss_xml = """<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0">
          <channel>
            <title>Test Feed</title>
            <item>
              <title>خبر کنکور</title>
              <description>&lt;p&gt;متن خبر&lt;/p&gt;</description>
              <link>https://site.ir/fa/news/9123456/test</link>
            </item>
            <item>
              <title>خبر با شناسه هش</title>
              <description>توضیحات</description>
              <guid>tag:example.org,2026:abc-1</guid>
            </item>
            <item>
              <title></title>
              <description></description>
              <link>https://site.ir/fa/news/111111/empty</link>
            </item>
            <item>
              <title>بدون شناسه</title>
              <description>دارای متن اما بدون لینک یا شناسه</description>
            </item>
            <item />
          </channel>
        </rss>"""
        rss_file.write_text(rss_xml, encoding="utf-8")

        agent = IngestRSSAgent()
        drafts = agent.ingest_source(
            SourceConfig(id="feed1", path=rss_file),
            self._ctx(stage_name="ingest"),
        )
        self.assertEqual(len(drafts), 5)
        self.assertIsNone(drafts[0].rejection)
        self.assertEqual(drafts[0].source_item_id, "9123456")
        self.assertIsNone(drafts[1].rejection)
        self.assertEqual(len(drafts[1].source_item_id), 12)

        self.assertIsNotNone(drafts[2].rejection)
        assert drafts[2].rejection is not None
        self.assertEqual(drafts[2].rejection.error_code, "empty_text")

        self.assertIsNotNone(drafts[3].rejection)
        assert drafts[3].rejection is not None
        self.assertEqual(drafts[3].rejection.error_code, "missing_item_id")

        self.assertIsNotNone(drafts[4].rejection)
        assert drafts[4].rejection is not None
        self.assertEqual(drafts[4].rejection.error_code, "malformed_entry")

    def test_strip_html_cleans_scripts_entities_and_rejects_empty(self) -> None:
        agent = StripHTMLAgent()
        item = _make_item(
            payload={
                "title": "<b>اطلاعیه&nbsp;مهم</b>",
                "body": "<script>alert(1)</script><style>.x{}</style><p>متن &amp; خبر</p>",
            }
        )
        res = agent.process_item(item, self._ctx())
        self.assertEqual(res.payload["title"], "اطلاعیه مهم")
        self.assertEqual(res.payload["body"], "متن & خبر")
        self.assertNotIn("<", res.payload["body"])
        self.assertNotIn("alert", res.payload["body"])

        empty_item = _make_item(
            payload={"title": "<div>&nbsp;</div>", "body": "<script>x()</script>"}
        )
        with self.assertRaises(ItemRejectionError) as ctx:
            agent.process_item(empty_item, self._ctx())
        self.assertEqual(ctx.exception.error_code, "empty_after_html_strip")

    def test_normalize_text_arabic_zwnj_and_signature_strip(self) -> None:
        agent = NormalizeTextAgent()
        raw = "نتايج  كنكور\u200c\u200c اعلام شد.\n\n🆔 @tizhushan_news\n@extra_channel"

        item = _make_item(payload={"title": "اطلاعيه", "body": raw})
        res_stripped = agent.process_item(
            item,
            self._ctx(stage_config={"strip_channel_signatures": True}),
        )
        self.assertEqual(res_stripped.payload["title"], "اطلاعیه")
        self.assertEqual(res_stripped.payload["body"], "نتایج کنکور اعلام شد.")
        self.assertNotIn("🆔", res_stripped.payload["body"])
        self.assertNotIn("@tizhushan_news", res_stripped.payload["body"])

        res_kept = agent.process_item(
            item,
            self._ctx(stage_config={"strip_channel_signatures": False}),
        )
        self.assertIn("🆔 @tizhushan_news", res_kept.payload["body"])

    def test_deduplicate_exact_hash_and_near_duplicate_jaccard(self) -> None:
        dedup = DeduplicateAgent()
        norm = NormalizeTextAgent()

        # Simulate 1001:102 and 1002:201 after normalize_text(strip_channel_signatures=True)
        norm_ctx = self._ctx(stage_config={"strip_channel_signatures": True})
        text_a = "نتایج آزمون ورودی مدارس نمونه دولتی روز پنجم اسفند روی درگاه اطلاع‌رسانی منتشر می‌شود."
        text_b = text_a + "\n\n🆔 @tizhushan_news"

        res_norm_a = norm.process_item(_make_item(source_item_id="102", payload={"body": text_a}), norm_ctx)
        res_norm_b = norm.process_item(_make_item(source_item_id="201", payload={"body": text_b}), norm_ctx)

        self.storage.upsert_ingested_success(
            item_key="proj_a:1001:102",
            project="proj_a",
            source_id="1001",
            source_item_id="102",
            next_stage="deduplicate",
            next_status=ItemStatus.PENDING,
            payload=res_norm_a.payload,
        )
        item_a = self.storage.get_item("proj_a:1001:102")
        assert item_a is not None
        res_dedup_a = dedup.process_item(
            item_a,
            self._ctx(stage_config={"similarity_threshold": 0.88}),
        )
        self.assertEqual(res_dedup_a.outcome, "ok")
        self.storage.commit_item_success(
            item_key=item_a.item_key,
            next_stage="format",
            next_status=ItemStatus.PENDING,
            payload={**item_a.payload, **res_dedup_a.payload},
            content_hash=res_dedup_a.content_hash,
            duplicate_of=None,
        )

        # Exact hash duplicate check
        item_b = _make_item(source_id="1002", source_item_id="201", payload=res_norm_b.payload)
        res_dedup_b = dedup.process_item(
            item_b,
            self._ctx(stage_config={"similarity_threshold": 0.88}),
        )
        self.assertEqual(res_dedup_b.outcome, "duplicate")
        self.assertEqual(res_dedup_b.duplicate_of, "proj_a:1001:102")

        # Near-duplicate Jaccard check (10/11 shared tokens = 0.909 >= 0.85)
        near_text = "نتایج آزمون ورودی مدارس نمونه دولتی پنجم اسفند روی درگاه اطلاع‌رسانی منتشر می‌شود."
        item_near = _make_item(source_id="1002", source_item_id="205", payload={"normalized_text": near_text})
        res_near = dedup.process_item(
            item_near,
            self._ctx(stage_config={"similarity_threshold": 0.85}),
        )
        self.assertEqual(res_near.outcome, "duplicate")
        self.assertEqual(res_near.duplicate_of, "proj_a:1001:102")

        # Distinct text is NOT a duplicate
        distinct_item = _make_item(
            source_id="1002",
            source_item_id="206",
            payload={"normalized_text": "شرایط ثبت‌نام و ترمیم معدل در نوبت دوم امتحانات اعلام شد."},
        )
        res_distinct = dedup.process_item(
            distinct_item,
            self._ctx(stage_config={"similarity_threshold": 0.85}),
        )
        self.assertEqual(res_distinct.outcome, "ok")

    def test_format_post_token_optimization_short_circuit(self) -> None:
        agent = FormatPostAgent()
        spy = _SpyLLMClient(response="متن خلاصه‌شده برای انتشار.")
        cfg = {
            "summarize_threshold": 50,
            "max_output_chars": 40,
            "include_title": True,
        }

        short_item = _make_item(
            payload={
                "title": "عنوان خبر",
                "normalized_text": "متن کوتاه زیر آستانه.",
                "link": "https://example.org/1",
            }
        )
        short_res = agent.process_item(short_item, self._ctx(stage_config=cfg, llm_client=spy))
        self.assertEqual(len(spy.calls), 0)
        self.assertFalse(short_res.payload["used_llm"])
        self.assertIn("عنوان خبر", short_res.payload["final_text"])
        self.assertIn("https://example.org/1", short_res.payload["final_text"])

        long_text = "الف " * 40  # > 50 chars
        long_item = _make_item(
            payload={
                "title": "عنوان بلند",
                "normalized_text": long_text.strip(),
            }
        )
        long_res = agent.process_item(long_item, self._ctx(stage_config=cfg, llm_client=spy))
        self.assertEqual(len(spy.calls), 1)
        self.assertEqual(spy.calls[0][1], 40)
        self.assertTrue(long_res.payload["used_llm"])
        self.assertIn("متن خلاصه‌شده برای انتشار.", long_res.payload["final_text"])

    def test_publish_defense_in_depth_approval_check(self) -> None:
        agent = PublishAgent()
        self.storage.upsert_ingested_success(
            item_key="proj_a:1001:101",
            project="proj_a",
            source_id="1001",
            source_item_id="101",
            next_stage="publish",
            next_status=ItemStatus.WAITING_APPROVAL,
            payload={"final_text": "متن آماده انتشار"},
        )
        item = self.storage.get_item("proj_a:1001:101")
        assert item is not None

        with self.assertRaises(ApprovalGateError):
            agent.process_item(item, self._ctx(stage_name="publish"))
        self.assertEqual(list(self.output_dir.glob("*.txt")), [])

        self.gate.approve_item("proj_a:1001:101")
        approved_item = self.storage.get_item("proj_a:1001:101")
        assert approved_item is not None
        res = agent.process_item(approved_item, self._ctx(stage_name="publish"))
        out_file = self.output_dir / "1001-101.txt"
        self.assertTrue(out_file.is_file())
        self.assertEqual(res.output_path, str(out_file))
        self.assertEqual(out_file.read_text(encoding="utf-8"), "متن آماده انتشار\n")

    def test_all_builtin_agents_have_clean_descriptions(self) -> None:
        from src.platform.registry import AgentRegistry

        registry = register_builtin_agents(AgentRegistry())
        names = registry.list_names()
        self.assertEqual(len(names), 8)
        for name in names:
            agent = registry.get(name)
            desc = getattr(agent, "description", "")
            self.assertIsInstance(desc, str)
            self.assertTrue(desc.strip(), f"Agent {name} is missing description")
            self.assertNotIn("\n", desc)


if __name__ == "__main__":
    unittest.main()
