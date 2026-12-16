from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.agents import register_builtin_agents
from src.agents.base import BaseAgent
from src.config_loader import SourceConfig
from src.platform.app import PlatformApp
from src.platform.models import (
    AgentContext,
    AgentResult,
    BugStatus,
    ItemRecord,
    ItemRejectionError,
    ItemStatus,
    SourceItemDraft,
)
from src.platform.registry import AgentRegistry


class _FlexibleSourceAgent(BaseAgent):
    name = "flex_source"
    is_source_agent = True

    def ingest_source(self, source: SourceConfig, ctx: AgentContext) -> list[SourceItemDraft]:
        rows = json.loads(source.path.read_text(encoding="utf-8"))
        drafts: list[SourceItemDraft] = []
        for row in rows:
            if row.get("reject_at_source"):
                drafts.append(
                    SourceItemDraft(
                        source_id=source.id,
                        source_item_id=str(row["id"]),
                        payload=dict(row),
                        rejection=ItemRejectionError("source_bad", "رد در مرحله ورودی"),
                    )
                )
            else:
                drafts.append(
                    SourceItemDraft(
                        source_id=source.id,
                        source_item_id=str(row["id"]),
                        payload=dict(row),
                    )
                )
        return drafts


class _SelectiveRejectAgent(BaseAgent):
    name = "selective_check"

    def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
        err_code = item.payload.get("fail_code")
        if err_code:
            raise ItemRejectionError(str(err_code), f"خطا: {err_code}")
        return AgentResult(
            outcome="ok",
            payload={"final_text": str(item.payload.get("text") or "ok")},
        )


class TestBugLedger(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _write_json(self, rel: str, rows: list[dict[str, object]]) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        return p

    def _write_yaml(self, content: str) -> Path:
        p = self.root / "config" / "projects.yaml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def test_deterministic_signature_and_single_vs_multi_project_scope(self) -> None:
        self._write_json(
            "sources/p1.json",
            [
                {"id": "1", "fail_code": "shared_err"},
                {"id": "2", "fail_code": "p1_only_err"},
            ],
        )
        self._write_json(
            "sources/p2.json",
            [
                {"id": "3", "fail_code": "shared_err"},
            ],
        )
        cfg = self._write_yaml(
            """
projects:
  proj_one:
    display_name: "P1"
    output_dir: "out/p1"
    sources:
      - id: "s1"
        path: "sources/p1.json"
    pipeline:
      - stage: ingest
        agent: flex_source
      - stage: check
        agent: selective_check
  proj_two:
    display_name: "P2"
    output_dir: "out/p2"
    sources:
      - id: "s2"
        path: "sources/p2.json"
    pipeline:
      - stage: ingest
        agent: flex_source
      - stage: check
        agent: selective_check
"""
        )
        reg = register_builtin_agents(AgentRegistry())
        reg.register(_FlexibleSourceAgent())
        reg.register(_SelectiveRejectAgent())

        app = PlatformApp.from_paths(
            config_path=cfg,
            db_path=self.root / "bugs.db",
            base_dir=self.root,
            registry=reg,
        )
        app.runner.run_all()

        self.assertEqual(app.bug_ledger.make_signature("selective_check", "shared_err"), "selective_check:shared_err")

        shared_bug = app.bug_ledger.get_bug("selective_check:shared_err")
        assert shared_bug is not None
        self.assertTrue(shared_bug.is_multi_project)
        self.assertEqual(shared_bug.projects_affected, ["proj_one", "proj_two"])
        self.assertEqual(shared_bug.occurrence_count, 2)
        self.assertEqual(shared_bug.affected_items, ["proj_one:s1:1", "proj_two:s2:3"])

        single_bug = app.bug_ledger.get_bug("selective_check:p1_only_err")
        assert single_bug is not None
        self.assertFalse(single_bug.is_multi_project)
        self.assertEqual(single_bug.projects_affected, ["proj_one"])
        self.assertEqual(single_bug.occurrence_count, 1)

    def test_auto_reopen_resolved_bug_on_recurrence(self) -> None:
        src = self._write_json("sources/p1.json", [{"id": "1", "fail_code": "recurring_err"}])
        cfg = self._write_yaml(
            """
projects:
  p1:
    display_name: "P1"
    output_dir: "out/p1"
    sources:
      - id: "s1"
        path: "sources/p1.json"
    pipeline:
      - stage: ingest
        agent: flex_source
      - stage: check
        agent: selective_check
"""
        )
        reg = register_builtin_agents(AgentRegistry())
        reg.register(_FlexibleSourceAgent())
        reg.register(_SelectiveRejectAgent())

        app = PlatformApp.from_paths(
            config_path=cfg,
            db_path=self.root / "reopen.db",
            base_dir=self.root,
            registry=reg,
        )
        app.runner.run_all()

        sig = "selective_check:recurring_err"
        updated = app.bug_ledger.set_status(sig, BugStatus.RESOLVED)
        self.assertEqual(updated.status, BugStatus.RESOLVED)

        # New item hits the exact same bug signature -> auto-reopens to OPEN
        src.write_text(
            json.dumps(
                [
                    {"id": "1", "fail_code": "recurring_err"},
                    {"id": "2", "fail_code": "recurring_err"},
                ]
            ),
            encoding="utf-8",
        )
        app.runner.run_all()

        reopened = app.bug_ledger.get_bug(sig)
        assert reopened is not None
        self.assertEqual(reopened.status, BugStatus.OPEN)
        self.assertEqual(reopened.occurrence_count, 2)

    def test_surgical_requeue_including_source_stage(self) -> None:
        src = self._write_json(
            "sources/p1.json",
            [
                {"id": "src_bad_1", "reject_at_source": True, "text": "fixed later"},
                {"id": "item_err_a", "fail_code": "err_a"},
                {"id": "item_err_b", "fail_code": "err_b"},
                {"id": "ok_item", "text": "healthy"},
            ],
        )
        cfg = self._write_yaml(
            """
projects:
  p1:
    display_name: "P1"
    output_dir: "out/p1"
    sources:
      - id: "s1"
        path: "sources/p1.json"
    pipeline:
      - stage: ingest
        agent: flex_source
      - stage: check
        agent: selective_check
      - stage: publish
        agent: publish
        human_gate: true
"""
        )
        reg = register_builtin_agents(AgentRegistry())
        reg.register(_FlexibleSourceAgent())
        reg.register(_SelectiveRejectAgent())

        app = PlatformApp.from_paths(
            config_path=cfg,
            db_path=self.root / "requeue.db",
            base_dir=self.root,
            registry=reg,
        )
        app.runner.run_all()

        # Requeue ONLY selective_check:err_a
        requeued_a = app.bug_ledger.requeue_bug("selective_check:err_a")
        self.assertEqual(requeued_a, ["p1:s1:item_err_a"])

        item_a = app.storage.get_item("p1:s1:item_err_a")
        item_b = app.storage.get_item("p1:s1:item_err_b")
        item_src = app.storage.get_item("p1:s1:src_bad_1")
        item_ok = app.storage.get_item("p1:s1:ok_item")
        assert item_a and item_b and item_src and item_ok

        self.assertEqual(item_a.status, ItemStatus.PENDING)
        self.assertEqual(item_a.current_stage, "check")
        self.assertIsNone(item_a.failed_bug_signature)

        # Other rejected items and waiting items remain untouched
        self.assertEqual(item_b.status, ItemStatus.REJECTED)
        self.assertEqual(item_b.failed_bug_signature, "selective_check:err_b")
        self.assertEqual(item_src.status, ItemStatus.REJECTED)
        self.assertEqual(item_ok.status, ItemStatus.WAITING_APPROVAL)

        # Source-stage requeue: fix source data, requeue flex_source:source_bad, run_project
        src.write_text(
            json.dumps(
                [
                    {"id": "src_bad_1", "reject_at_source": False, "text": "now valid"},
                    {"id": "item_err_a", "fail_code": "err_a"},
                    {"id": "item_err_b", "fail_code": "err_b"},
                    {"id": "ok_item", "text": "healthy"},
                ]
            ),
            encoding="utf-8",
        )
        requeued_src = app.bug_ledger.requeue_bug("flex_source:source_bad")
        self.assertEqual(requeued_src, ["p1:s1:src_bad_1"])

        src_pending = app.storage.get_item("p1:s1:src_bad_1")
        assert src_pending is not None
        self.assertEqual(src_pending.status, ItemStatus.PENDING)
        self.assertEqual(src_pending.current_stage, "ingest")

        app.runner.run_project("p1")
        src_after = app.storage.get_item("p1:s1:src_bad_1")
        assert src_after is not None
        self.assertEqual(src_after.status, ItemStatus.WAITING_APPROVAL)


if __name__ == "__main__":
    unittest.main()
