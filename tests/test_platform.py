from __future__ import annotations

import contextlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.agents import register_builtin_agents
from src.agents.base import BaseAgent
from src.config_loader import ConfigValidationError, SourceConfig, load_config
from src.platform.app import PlatformApp
from src.platform.models import (
    AgentContext,
    AgentResult,
    ItemRecord,
    ItemStatus,
    RunStatus,
    SourceItemDraft,
)
from src.platform.registry import AgentRegistry


class _FlakyItemAgent(BaseAgent):
    """Fails a fixed number of times with RuntimeError before succeeding."""

    name = "flaky_item"
    max_retries = 2

    def __init__(self, fail_times: int) -> None:
        self.fail_times = fail_times
        self.calls = 0

    def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError(f"transient failure #{self.calls}")
        return AgentResult(
            outcome="ok",
            payload={"final_text": f"ok:{item.payload.get('text', '')}"},
        )


class _SimpleSourceAgent(BaseAgent):
    name = "simple_source"
    is_source_agent = True

    def ingest_source(self, source: SourceConfig, ctx: AgentContext) -> list[SourceItemDraft]:
        rows = json.loads(source.path.read_text(encoding="utf-8"))
        return [
            SourceItemDraft(
                source_id=source.id,
                source_item_id=str(row["id"]),
                payload={"text": str(row["text"])},
            )
            for row in rows
        ]


class _CustomSuffixAgent(BaseAgent):
    name = "custom_suffix"

    def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
        suffix = str(ctx.stage_config.get("suffix", "!"))
        text = str(item.payload.get("text") or "")
        return AgentResult(
            outcome="ok",
            payload={"final_text": f"{text} {suffix}", "text": f"{text} {suffix}"},
        )


class TestPlatform(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _write_json_source(self, rel_path: str, rows: list[dict[str, object]]) -> Path:
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        return target

    def _write_yaml(self, content: str, filename: str = "projects.yaml") -> Path:
        cfg_path = self.root / "config" / filename
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(content, encoding="utf-8")
        return cfg_path

    def test_idempotency_on_double_run(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        app = PlatformApp.from_paths(
            config_path=repo_root / "config" / "projects.yaml",
            db_path=self.root / "platform.db",
            output_dir=self.root / "output",
            base_dir=repo_root,
        )

        app.runner.run_all()
        with contextlib.closing(sqlite3.connect(app.storage.db_path)) as conn:
            snap_items_1 = conn.execute(
                "SELECT item_key, current_stage, status, content_hash FROM items ORDER BY item_key"
            ).fetchall()
            snap_errors_1 = conn.execute(
                "SELECT bug_signature, item_key, error_code FROM errors ORDER BY id"
            ).fetchall()
            snap_bugs_1 = conn.execute(
                "SELECT signature, status, occurrence_count FROM bugs ORDER BY signature"
            ).fetchall()

        second_summaries = app.runner.run_all()
        with contextlib.closing(sqlite3.connect(app.storage.db_path)) as conn:
            snap_items_2 = conn.execute(
                "SELECT item_key, current_stage, status, content_hash FROM items ORDER BY item_key"
            ).fetchall()
            snap_errors_2 = conn.execute(
                "SELECT bug_signature, item_key, error_code FROM errors ORDER BY id"
            ).fetchall()
            snap_bugs_2 = conn.execute(
                "SELECT signature, status, occurrence_count FROM bugs ORDER BY signature"
            ).fetchall()

        self.assertEqual(snap_items_1, snap_items_2)
        self.assertEqual(snap_errors_1, snap_errors_2)
        self.assertEqual(snap_bugs_1, snap_bugs_2)
        self.assertTrue(all(s.items_processed == 0 for s in second_summaries))
        self.assertEqual(list((self.root / "output").rglob("*.txt")), [])

    def test_transient_retry_attempts_and_failure_isolation(self) -> None:
        self._write_json_source("sources/a.json", [{"id": "1", "text": "alpha"}])
        self._write_json_source("sources/b.json", [{"id": "2", "text": "beta"}])

        # Case 1: 2 transient failures -> succeeds on 3rd attempt (max_retries=2 => max_attempts=3)
        cfg_path = self._write_yaml(
            """
platform:
  stuck_item_minutes: 60
  stale_run_minutes: 30
  default_max_retries: 2
projects:
  proj_retry_ok:
    display_name: "Retry OK"
    output_dir: "out/retry_ok"
    sources:
      - id: "s1"
        path: "sources/a.json"
    pipeline:
      - stage: ingest
        agent: simple_source
      - stage: work
        agent: flaky_item
      - stage: publish
        agent: publish
        human_gate: true
  proj_healthy:
    display_name: "Healthy"
    output_dir: "out/healthy"
    sources:
      - id: "s2"
        path: "sources/b.json"
    pipeline:
      - stage: ingest
        agent: simple_source
      - stage: work
        agent: custom_suffix
      - stage: publish
        agent: publish
        human_gate: true
"""
        )

        reg1 = register_builtin_agents(AgentRegistry())
        reg1.register(_SimpleSourceAgent())
        reg1.register(_FlakyItemAgent(fail_times=2))
        reg1.register(_CustomSuffixAgent())

        app1 = PlatformApp.from_paths(
            config_path=cfg_path,
            db_path=self.root / "retry_ok.db",
            base_dir=self.root,
            registry=reg1,
        )
        summaries1 = app1.runner.run_all()
        work_run1 = next(s for s in summaries1 if s.project == "proj_retry_ok" and s.stage_name == "work")
        self.assertEqual(work_run1.status, RunStatus.SUCCESS)
        self.assertEqual(work_run1.attempts, 3)

        # Case 2: 5 failures (> max_retries=2) -> fails cleanly after 3 attempts, isolates crash, proj_healthy still runs
        reg2 = register_builtin_agents(AgentRegistry())
        reg2.register(_SimpleSourceAgent())
        reg2.register(_FlakyItemAgent(fail_times=5))
        reg2.register(_CustomSuffixAgent())

        app2 = PlatformApp.from_paths(
            config_path=cfg_path,
            db_path=self.root / "retry_fail.db",
            base_dir=self.root,
            registry=reg2,
        )
        summaries2 = app2.runner.run_all()
        work_run2 = next(s for s in summaries2 if s.project == "proj_retry_ok" and s.stage_name == "work")
        healthy_work = next(s for s in summaries2 if s.project == "proj_healthy" and s.stage_name == "work")

        self.assertEqual(work_run2.status, RunStatus.FAILED)
        self.assertEqual(work_run2.attempts, 3)
        self.assertEqual(healthy_work.status, RunStatus.SUCCESS)

        failed_item = app2.storage.get_item("proj_retry_ok:s1:1")
        assert failed_item is not None
        self.assertEqual(failed_item.status, ItemStatus.PENDING)
        self.assertIsNotNone(app2.bug_ledger.get_bug("flaky_item:RuntimeError"))

        healthy_item = app2.storage.get_item("proj_healthy:s2:2")
        assert healthy_item is not None
        self.assertEqual(healthy_item.status, ItemStatus.WAITING_APPROVAL)

    def test_human_gate_cannot_be_bypassed_even_with_db_status_tampering(self) -> None:
        self._write_json_source("sources/a.json", [{"id": "1", "text": "hello gate"}])
        cfg_path = self._write_yaml(
            """
projects:
  gated:
    display_name: "Gated"
    output_dir: "out/gated"
    sources:
      - id: "s1"
        path: "sources/a.json"
    pipeline:
      - stage: ingest
        agent: simple_source
      - stage: work
        agent: custom_suffix
      - stage: publish
        agent: publish
        human_gate: true
"""
        )
        reg = register_builtin_agents(AgentRegistry())
        reg.register(_SimpleSourceAgent())
        reg.register(_CustomSuffixAgent())

        app = PlatformApp.from_paths(
            config_path=cfg_path,
            db_path=self.root / "gate.db",
            base_dir=self.root,
            registry=reg,
        )
        app.runner.run_project("gated")
        self.assertEqual(list((self.root / "out" / "gated").glob("*.txt")), [])

        # Tamper items.status='approved' directly without an approvals row -> still blocked!
        with contextlib.closing(sqlite3.connect(app.storage.db_path)) as conn:
            conn.execute("UPDATE items SET status = 'approved' WHERE item_key = 'gated:s1:1'")
            conn.commit()
        app.runner.run_stage("gated", "publish")
        self.assertEqual(list((self.root / "out" / "gated").glob("*.txt")), [])

        # Restore to waiting_approval, approve properly through ApprovalGate, then publish
        with contextlib.closing(sqlite3.connect(app.storage.db_path)) as conn:
            conn.execute("UPDATE items SET status = 'waiting_approval' WHERE item_key = 'gated:s1:1'")
            conn.commit()
        app.approval_gate.approve_item("gated:s1:1")
        approvals = app.approval_gate.list_approvals(project="gated")
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approvals[0].item_key, "gated:s1:1")
        self.assertEqual(approvals[0].project, "gated")
        self.assertEqual(approvals[0].item_status, ItemStatus.APPROVED)

        app.runner.run_stage("gated", "publish")
        self.assertTrue((self.root / "out" / "gated" / "s1-1.txt").is_file())

    def test_all_items_rejected_batch_returns_partial_not_failed(self) -> None:
        self._write_json_source("sources/only_bad.json", [{"id": "1", "text": "bad"}])
        cfg_path = self._write_yaml(
            """
projects:
  reject_proj:
    display_name: "Reject Proj"
    output_dir: "out/reject_proj"
    sources:
      - id: "s1"
        path: "sources/only_bad.json"
    pipeline:
      - stage: ingest
        agent: simple_source
      - stage: validate
        agent: validate_source
        config:
          allowed_references: ["only_trusted"]
"""
        )
        reg = register_builtin_agents(AgentRegistry())
        reg.register(_SimpleSourceAgent())
        app = PlatformApp.from_paths(
            config_path=cfg_path,
            db_path=self.root / "partial.db",
            base_dir=self.root,
            registry=reg,
        )
        summaries = app.runner.run_project("reject_proj")
        validate_run = next(s for s in summaries if s.stage_name == "validate")
        self.assertEqual(validate_run.items_succeeded, 0)
        self.assertEqual(validate_run.items_failed, 1)
        self.assertEqual(validate_run.status, RunStatus.PARTIAL)

    def test_fail_fast_config_validation(self) -> None:
        reg = register_builtin_agents(AgentRegistry())

        bad_unknown_agent = self._write_yaml(
            """
projects:
  p1:
    display_name: "P1"
    output_dir: "out/p1"
    sources:
      - id: "s1"
        path: "sources/a.json"
    pipeline:
      - stage: ingest
        agent: nonexistent_agent
""",
            filename="bad_agent.yaml",
        )
        with self.assertRaises(ConfigValidationError):
            load_config(bad_unknown_agent, registry=reg, base_dir=self.root)

        bad_dup_stage = self._write_yaml(
            """
projects:
  p1:
    display_name: "P1"
    output_dir: "out/p1"
    sources:
      - id: "s1"
        path: "sources/a.json"
    pipeline:
      - stage: ingest
        agent: ingest_telegram
      - stage: ingest
        agent: normalize_text
""",
            filename="dup_stage.yaml",
        )
        with self.assertRaises(ConfigValidationError):
            load_config(bad_dup_stage, registry=reg, base_dir=self.root)

        bad_empty_projects = self._write_yaml("projects: {}\n", filename="empty_projects.yaml")
        with self.assertRaises(ConfigValidationError):
            load_config(bad_empty_projects, registry=reg, base_dir=self.root)

        with self.assertRaises(ConfigValidationError):
            load_config(self.root / "does_not_exist.yaml", registry=reg, base_dir=self.root)

    def test_zero_code_dynamic_new_project_and_dynamic_new_agent(self) -> None:
        # Dynamic new project reusing existing built-in agents in custom pipeline order
        rss_path = self.root / "sources" / "news.xml"
        rss_path.parent.mkdir(parents=True, exist_ok=True)
        rss_path.write_text(
            """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>Dynamic</title>
<item><title>عنوان</title><description>&lt;p&gt;متن خبر آموزشی&lt;/p&gt;</description><link>https://site.ir/news/555123</link></item>
</channel></rss>""",
            encoding="utf-8",
        )
        dyn_project_cfg = self._write_yaml(
            """
projects:
  custom_third_project:
    display_name: "پروژه سوم پویا"
    output_dir: "out/custom_third"
    sources:
      - id: "dyn"
        path: "sources/news.xml"
    pipeline:
      - stage: ingest
        agent: ingest_rss
      - stage: clean
        agent: strip_html
      - stage: norm
        agent: normalize_text
        config:
          strip_channel_signatures: false
      - stage: fmt
        agent: format_post
        config:
          summarize_threshold: 280
          max_output_chars: 320
          include_title: true
      - stage: pub
        agent: publish
        human_gate: true
""",
            filename="dyn_proj.yaml",
        )
        app_proj = PlatformApp.from_paths(
            config_path=dyn_project_cfg,
            db_path=self.root / "dyn_proj.db",
            base_dir=self.root,
        )
        app_proj.runner.run_all()
        item = app_proj.storage.get_item("custom_third_project:dyn:555123")
        assert item is not None
        self.assertEqual(item.status, ItemStatus.WAITING_APPROVAL)
        app_proj.approval_gate.approve_all_waiting("custom_third_project")
        app_proj.runner.run_stage("custom_third_project", "pub")
        self.assertTrue((self.root / "out" / "custom_third" / "dyn-555123.txt").is_file())

        # Dynamic new agent registered at runtime with zero platform code edits
        self._write_json_source("sources/dyn_agent.json", [{"id": "7", "text": "سلام"}])
        dyn_agent_cfg = self._write_yaml(
            """
projects:
  with_custom_agent:
    display_name: "Dynamic Agent Project"
    output_dir: "out/dyn_agent"
    sources:
      - id: "da"
        path: "sources/dyn_agent.json"
    pipeline:
      - stage: ingest
        agent: simple_source
      - stage: decorate
        agent: custom_suffix
        config:
          suffix: "تأییدشده"
      - stage: publish
        agent: publish
        human_gate: true
""",
            filename="dyn_agent.yaml",
        )
        reg = register_builtin_agents(AgentRegistry())
        reg.register(_SimpleSourceAgent())
        reg.register(_CustomSuffixAgent())
        app_agent = PlatformApp.from_paths(
            config_path=dyn_agent_cfg,
            db_path=self.root / "dyn_agent.db",
            base_dir=self.root,
            registry=reg,
        )
        app_agent.runner.run_all()
        app_agent.approval_gate.approve_item("with_custom_agent:da:7")
        app_agent.runner.run_stage("with_custom_agent", "publish")
        published = (self.root / "out" / "dyn_agent" / "da-7.txt").read_text(encoding="utf-8")
        self.assertEqual(published.strip(), "سلام تأییدشده")


if __name__ == "__main__":
    unittest.main()
