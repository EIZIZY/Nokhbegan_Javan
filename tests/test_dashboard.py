from __future__ import annotations

import contextlib
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.agents import register_builtin_agents
from src.agents.base import BaseAgent
from src.config_loader import SourceConfig, load_config
from src.dashboard.generator import collect_dashboard_data, generate_dashboard
from src.platform.app import PlatformApp
from src.platform.models import (
    AgentContext,
    AgentResult,
    ItemRecord,
    ItemRejectionError,
    SourceItemDraft,
)
from src.platform.registry import AgentRegistry
from src.platform.storage import PlatformStorage


class _DynSourceAgent(BaseAgent):
    name = "dyn_source"
    is_source_agent = True

    def ingest_source(self, source: SourceConfig, ctx: AgentContext) -> list[SourceItemDraft]:
        rows = json.loads(source.path.read_text(encoding="utf-8"))
        return [
            SourceItemDraft(
                source_id=source.id,
                source_item_id=str(row["id"]),
                payload=dict(row),
            )
            for row in rows
        ]


class _DynWorkerAgent(BaseAgent):
    name = "dyn_worker_agent"

    def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
        if item.payload.get("reject"):
            raise ItemRejectionError("dyn_err", "خطای آزمایشی داشبورد")
        return AgentResult(outcome="ok", payload={"final_text": str(item.payload.get("text") or "ok")})


class TestDashboard(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _assert_no_external_assets(self, html_text: str) -> None:
        lowered = html_text.lower()
        self.assertNotIn("http://", lowered)
        self.assertNotIn("https://", lowered)
        self.assertNotIn("<link", lowered)
        self.assertNotIn("fetch(", lowered)

    def _assert_all_six_sections(self, html_text: str) -> None:
        for section_id in (
            "section-running",
            "section-latest-runs",
            "section-pipeline",
            "section-errors",
            "section-stuck-waiting",
            "section-bugs",
        ):
            self.assertIn(f'id="{section_id}"', html_text)
        for heading in (
            "۱. در حال اجرا",
            "۲. آخرین اجرای هر ترکیب ایجنت و پروژه",
            "۳. وضعیت اقلام هر پروژه",
            "۴. ده خطای آخر",
            "۵. موارد گیرکرده و در انتظار",
            "۶. دفتر باگ",
        ):
            self.assertIn(heading, html_text)

    def test_empty_db_and_missing_db_rendering(self) -> None:
        empty_db = self.root / "empty.db"
        PlatformStorage(empty_db)
        out_empty = self.root / "dash_empty.html"

        generate_dashboard(db_path=empty_db, output_path=out_empty)
        self.assertTrue(out_empty.is_file())
        html_empty = out_empty.read_text(encoding="utf-8")
        self.assertIn('<html lang="fa" dir="rtl">', html_empty)
        self._assert_all_six_sections(html_empty)
        self._assert_no_external_assets(html_empty)

        missing_db = self.root / "missing.db"
        out_missing = self.root / "dash_missing.html"
        generate_dashboard(db_path=missing_db, output_path=out_missing)
        self.assertTrue(out_missing.is_file())
        html_missing = out_missing.read_text(encoding="utf-8")
        self._assert_all_six_sections(html_missing)
        self._assert_no_external_assets(html_missing)

        # Strict SQLite-only project discovery: passing config on empty DB must NOT create ghost projects
        repo_root = Path(__file__).resolve().parents[1]
        repo_cfg = load_config(repo_root / "config" / "projects.yaml", base_dir=repo_root)
        empty_with_cfg = collect_dashboard_data(db_path=empty_db, config=repo_cfg)
        self.assertEqual(empty_with_cfg.project_breakdowns, [])

    def test_dynamic_projects_agents_stuck_waiting_and_bug_scopes(self) -> None:
        src1 = self.root / "sources" / "p1.json"
        src2 = self.root / "sources" / "p2.json"
        src1.parent.mkdir(parents=True, exist_ok=True)
        src1.write_text(
            json.dumps(
                [
                    {"id": str(idx), "text": f"قلم منتظر تایید شماره {idx} https://example.org/item/{idx}"}
                    for idx in range(1, 13)
                ]
                + [{"id": "999", "reject": True}],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        src2.write_text(
            json.dumps(
                [
                    {"id": "3", "reject": True},
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        cfg_path = self.root / "config" / "projects.yaml"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            """
platform:
  stuck_item_minutes: 60
  stale_run_minutes: 30
  default_max_retries: 1
projects:
  alpha_custom_proj:
    display_name: "پروژه سفارشی آلفا"
    output_dir: "out/alpha"
    sources:
      - id: "s1"
        path: "sources/p1.json"
    pipeline:
      - stage: ingest
        agent: dyn_source
      - stage: work
        agent: dyn_worker_agent
      - stage: publish
        agent: publish
        human_gate: true
  beta_custom_proj:
    display_name: "پروژه سفارشی بتا"
    output_dir: "out/beta"
    sources:
      - id: "s2"
        path: "sources/p2.json"
    pipeline:
      - stage: ingest
        agent: dyn_source
      - stage: work
        agent: dyn_worker_agent
""",
            encoding="utf-8",
        )

        reg = register_builtin_agents(AgentRegistry())
        reg.register(_DynSourceAgent())
        reg.register(_DynWorkerAgent())

        db_path = self.root / "platform.db"
        app = PlatformApp.from_paths(
            config_path=cfg_path,
            db_path=db_path,
            base_dir=self.root,
            registry=reg,
        )
        app.runner.run_all()

        # Approve 1 item to populate Human Approval Audit Ledger (#section-approvals)
        app.approval_gate.approve_item("alpha_custom_proj:s1:12")

        # Insert an old pending item, an old approved item, and an old running run
        old_time = (datetime.now(timezone.utc) - timedelta(minutes=120)).isoformat()
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            conn.execute(
                """
                INSERT INTO items (
                    item_key, project, source_id, source_item_id,
                    current_stage, status, payload_json,
                    stage_entered_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "alpha_custom_proj:s1:99",
                    "alpha_custom_proj",
                    "s1",
                    "99",
                    "work",
                    "pending",
                    "{}",
                    old_time,
                    old_time,
                    old_time,
                ),
            )
            conn.execute(
                "UPDATE items SET updated_at = ? WHERE item_key = 'alpha_custom_proj:s1:12'",
                (old_time,),
            )
            conn.execute(
                """
                INSERT INTO runs (
                    project, stage_name, agent_name, status, started_at, attempts
                ) VALUES (?, ?, ?, ?, ?, 1)
                """,
                ("alpha_custom_proj", "work", "dyn_worker_agent", "running", old_time),
            )
            conn.commit()

        data = collect_dashboard_data(
            db_path=db_path,
            config=app.config,
            registry=reg,
        )
        stuck_statuses = {item.item_key: item.status for item in data.stuck_items}
        self.assertEqual(stuck_statuses.get("alpha_custom_proj:s1:99"), "pending")
        self.assertEqual(stuck_statuses.get("alpha_custom_proj:s1:12"), "approved")
        alpha_bd = next(bd for bd in data.project_breakdowns if bd.project == "alpha_custom_proj")
        self.assertEqual(alpha_bd.stage_counts["publish"], 12)  # 11 waiting_approval + 1 approved

        out_html = self.root / "dashboard.html"
        generate_dashboard(
            db_path=db_path,
            output_path=out_html,
            config=app.config,
            registry=reg,
            storage=app.storage,
        )
        html_text = out_html.read_text(encoding="utf-8")

        self._assert_all_six_sections(html_text)
        self._assert_no_external_assets(html_text)

        # Dynamic projects and agents rendered without template edits
        self.assertIn("alpha_custom_proj", html_text)
        self.assertIn("beta_custom_proj", html_text)
        self.assertIn("پروژه سفارشی آلفا", html_text)
        self.assertIn("dyn_worker_agent", html_text)
        self.assertIn("dyn_source", html_text)
        self.assertIn('id="section-agents"', html_text)
        self.assertIn('id="section-approvals"', html_text)

        # Waiting approval item + copyable approve command + 10-row cap until-found
        self.assertIn("alpha_custom_proj:s1:1", html_text)
        self.assertIn("approve alpha_custom_proj:s1:1", html_text)
        self.assertIn('hidden="until-found"', html_text)

        # Stuck item & stale run
        self.assertIn("alpha_custom_proj:s1:99", html_text)
        self.assertIn("در حال اجرا", html_text)

        # Bug ledger multi-project scope pill & requeue command
        self.assertIn("dyn_worker_agent:dyn_err", html_text)
        self.assertIn("چندپروژه‌ای — اشکال ایجنت", html_text)
        self.assertIn("bugs requeue dyn_worker_agent:dyn_err", html_text)


if __name__ == "__main__":
    unittest.main()
