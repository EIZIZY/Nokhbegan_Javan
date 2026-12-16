from __future__ import annotations

import json
import socket
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from src.agents import BaseAgent, register_builtin_agents
from src.dashboard.generator import generate_dashboard
from src.platform.app import PlatformApp
from src.platform.models import (
    AgentContext,
    AgentResult,
    ApprovalGateError,
    ItemRecord,
    LLMMode,
    RunStatus,
)
from src.platform.registry import AgentRegistry


@dataclass(frozen=True)
class SelftestCheckResult:
    label: str
    passed: bool
    detail: str = ""


def _snapshot_db(db_path: Path) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    conn = sqlite3.connect(str(db_path))
    try:
        items = conn.execute(
            """
            SELECT item_key, current_stage, status, content_hash, duplicate_of,
                   failed_stage, failed_bug_signature
            FROM items
            ORDER BY item_key ASC
            """
        ).fetchall()
        errors = conn.execute(
            """
            SELECT bug_signature, project, stage_name, agent_name, item_key, error_code
            FROM errors
            ORDER BY id ASC
            """
        ).fetchall()
        bugs = conn.execute(
            """
            SELECT signature, agent_name, error_code, status, occurrence_count
            FROM bugs
            ORDER BY signature ASC
            """
        ).fetchall()
        return items, errors, bugs
    finally:
        conn.close()


def _snapshot_files(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _check_idempotency(config_path: Path, base_dir: Path) -> SelftestCheckResult:
    label = "اجرای دوباره"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "platform.db"
            out_dir = tmp_dir / "output"
            app = PlatformApp.from_paths(
                config_path=config_path,
                db_path=db_path,
                output_dir=out_dir,
                llm_mode=LLMMode.OFFLINE,
                base_dir=base_dir,
            )
            first_runs = app.runner.run_all()
            snap1_db = _snapshot_db(db_path)
            snap1_files = _snapshot_files(out_dir)

            second_runs = app.runner.run_all()
            snap2_db = _snapshot_db(db_path)
            snap2_files = _snapshot_files(out_dir)

            if not snap1_db[0]:
                return SelftestCheckResult(label, False, "هیچ قلمی در اجرای اول ثبت نشد")
            if snap1_db != snap2_db:
                return SelftestCheckResult(label, False, "وضعیت پایگاه داده در اجرای دوم تغییر کرد")
            if snap1_files != snap2_files:
                return SelftestCheckResult(label, False, "فایل‌های خروجی در اجرای دوم تغییر کردند")
            if any(run.items_processed != 0 for run in second_runs):
                return SelftestCheckResult(label, False, "اجرای دوم نباید قلم جدیدی پردازش کند")
            if not first_runs:
                return SelftestCheckResult(label, False, "هیچ اجرایی ثبت نشد")
            return SelftestCheckResult(label, True, f"{len(snap1_db[0])} قلم بدون تغییر در اجرای دوم")
    except Exception as exc:
        return SelftestCheckResult(label, False, str(exc))


def _check_human_gate(config_path: Path, base_dir: Path) -> SelftestCheckResult:
    label = "دروازه انسانی"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "platform.db"
            out_dir = tmp_dir / "output"
            app = PlatformApp.from_paths(
                config_path=config_path,
                db_path=db_path,
                output_dir=out_dir,
                llm_mode=LLMMode.OFFLINE,
                base_dir=base_dir,
            )
            app.runner.run_all()

            txt_files = list(out_dir.rglob("*.txt")) if out_dir.exists() else []
            if txt_files:
                return SelftestCheckResult(label, False, f"{len(txt_files)} فایل بدون تأیید انسانی نوشته شد")

            conn = sqlite3.connect(str(db_path))
            try:
                pub_cnt = conn.execute("SELECT COUNT(*) FROM items WHERE status = 'published'").fetchone()[0]
                waiting_row = conn.execute(
                    "SELECT item_key FROM items WHERE status = 'waiting_approval' ORDER BY item_key LIMIT 1"
                ).fetchone()
            finally:
                conn.close()

            if pub_cnt != 0:
                return SelftestCheckResult(label, False, "اقلام بدون تأیید انسانی منتشر شدند")
            if waiting_row is None:
                return SelftestCheckResult(label, False, "هیچ قلمی در وضعیت در انتظار تأیید یافت نشد")

            waiting_item = app.storage.get_item(str(waiting_row[0]))
            assert waiting_item is not None
            proj_cfg = app.config.projects[waiting_item.project]
            publish_agent = app.registry.get("publish")
            ctx = AgentContext(
                project=waiting_item.project,
                stage_name="publish",
                stage_config={},
                output_dir=proj_cfg.output_dir,
                base_dir=app.config.base_dir,
                llm_client=app.llm_client,
                storage=app.storage,
                approval_gate=app.approval_gate,
            )
            try:
                publish_agent.process_item(waiting_item, ctx)
                return SelftestCheckResult(label, False, "فراخوانی مستقیم انتشار بدون تأیید مسدود نشد")
            except ApprovalGateError:
                pass

            txt_after = list(out_dir.rglob("*.txt")) if out_dir.exists() else []
            if txt_after:
                return SelftestCheckResult(label, False, "پس از مسدودسازی نیز فایل خروجی ایجاد شد")
            return SelftestCheckResult(label, True, "هیچ فایلی بدون تأیید انسانی منتشر نشد")
    except Exception as exc:
        return SelftestCheckResult(label, False, str(exc))


def _check_no_silent_errors(config_path: Path, base_dir: Path) -> SelftestCheckResult:
    label = "خطای بی‌صدا"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "platform.db"
            out_dir = tmp_dir / "output"
            app = PlatformApp.from_paths(
                config_path=config_path,
                db_path=db_path,
                output_dir=out_dir,
                llm_mode=LLMMode.OFFLINE,
                base_dir=base_dir,
            )
            app.runner.run_all()

            bugs_by_sig = {bug.signature: bug for bug in app.bug_ledger.list_bugs()}
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            try:
                rejected_rows = conn.execute(
                    "SELECT item_key, failed_bug_signature FROM items WHERE status = 'rejected'"
                ).fetchall()
                if not rejected_rows:
                    return SelftestCheckResult(label, False, "هیچ قلم ردشده‌ای برای بررسی ثبت نشد")
                for row in rejected_rows:
                    item_key = str(row["item_key"])
                    sig = row["failed_bug_signature"]
                    if not sig:
                        return SelftestCheckResult(label, False, f"قلم ردشده {item_key} فاقد امضای باگ است")
                    err_row = conn.execute(
                        "SELECT id FROM errors WHERE item_key = ? AND bug_signature = ?",
                        (item_key, str(sig)),
                    ).fetchone()
                    if err_row is None:
                        return SelftestCheckResult(label, False, f"برای {item_key} رکوردی در جدول errors ثبت نشد")
                    if str(sig) not in bugs_by_sig:
                        return SelftestCheckResult(label, False, f"امضای {sig} در دفتر باگ یافت نشد")
            finally:
                conn.close()
            return SelftestCheckResult(label, True, f"{len(rejected_rows)} قلم ردشده با ثبت کامل خطا و باگ")
    except Exception as exc:
        return SelftestCheckResult(label, False, str(exc))


def _check_dynamic_new_agent(base_dir: Path) -> SelftestCheckResult:
    label = "ایجنت تازه"
    try:
        class TempSelftestAgent(BaseAgent):
            name = "temp_selftest_agent"
            is_source_agent = False

            def process_item(self, item: ItemRecord, ctx: AgentContext) -> AgentResult:
                del ctx
                updated_payload = dict(item.payload)
                updated_payload["selftest_tagged"] = True
                return AgentResult(outcome="ok", payload=updated_payload)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_path = tmp_dir / "source.json"
            src_payload = {
                "id": 9001,
                "name": "کانال آزمون",
                "messages": [{"id": 1, "text": "اطلاعیه آزمایشی برای بررسی ایجنت تازه"}],
            }
            src_path.write_text(json.dumps(src_payload, ensure_ascii=False), encoding="utf-8")

            cfg_path = tmp_dir / "agent_test.yaml"
            cfg_data = {
                "platform": {"stuck_item_minutes": 60, "stale_run_minutes": 30, "default_max_retries": 1},
                "projects": {
                    "agent_probe": {
                        "display_name": "پروژه آزمون ایجنت",
                        "output_dir": str(tmp_dir / "out" / "agent_probe"),
                        "sources": [{"id": "9001", "path": str(src_path)}],
                        "pipeline": [
                            {"stage": "ingest", "agent": "ingest_telegram"},
                            {"stage": "custom_tag", "agent": "temp_selftest_agent"},
                            {"stage": "format", "agent": "format_post", "config": {"summarize_threshold": 280}},
                            {"stage": "publish", "agent": "publish", "human_gate": True},
                        ],
                    }
                },
            }
            cfg_path.write_text(yaml.safe_dump(cfg_data, allow_unicode=True, sort_keys=False), encoding="utf-8")

            registry = register_builtin_agents(AgentRegistry())
            registry.register(TempSelftestAgent())

            db_path = tmp_dir / "platform.db"
            dash_path = tmp_dir / "dashboard.html"
            app = PlatformApp.from_paths(
                config_path=cfg_path,
                db_path=db_path,
                output_dir=tmp_dir / "out",
                llm_mode=LLMMode.OFFLINE,
                base_dir=tmp_dir,
                registry=registry,
            )
            app.runner.run_all()
            generate_dashboard(db_path=db_path, output_path=dash_path, config=app.config, registry=registry, storage=app.storage)

            conn = sqlite3.connect(str(db_path))
            try:
                run_row = conn.execute(
                    "SELECT status FROM runs WHERE agent_name = 'temp_selftest_agent'"
                ).fetchone()
            finally:
                conn.close()

            html_text = dash_path.read_text(encoding="utf-8")
            if run_row is None or str(run_row[0]) != RunStatus.SUCCESS.value:
                return SelftestCheckResult(label, False, "اجرای temp_selftest_agent در جدول runs ثبت نشد")
            if "temp_selftest_agent" not in html_text:
                return SelftestCheckResult(label, False, "نام temp_selftest_agent در داشبورد دیده نشد")
            return SelftestCheckResult(label, True, "ایجنت تازه بدون تغییر کد پلتفرم اجرا و نمایش داده شد")
    except Exception as exc:
        return SelftestCheckResult(label, False, str(exc))


def _check_dynamic_new_project(base_dir: Path) -> SelftestCheckResult:
    label = "پروژه تازه"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_path = tmp_dir / "feed.json"
            src_payload = {
                "id": 9002,
                "name": "کانال پروژه تازه",
                "messages": [{"id": 10, "text": "خبر نمونه برای بررسی پروژه تازه بدون تغییر کد"}],
            }
            src_path.write_text(json.dumps(src_payload, ensure_ascii=False), encoding="utf-8")

            cfg_path = tmp_dir / "project_test.yaml"
            cfg_data = {
                "platform": {"stuck_item_minutes": 60, "stale_run_minutes": 30, "default_max_retries": 1},
                "projects": {
                    "temp_selftest_project": {
                        "display_name": "پروژه موقت خودآزمایی",
                        "output_dir": str(tmp_dir / "out" / "temp_selftest_project"),
                        "sources": [{"id": "9002", "path": str(src_path)}],
                        "pipeline": [
                            {"stage": "ingest", "agent": "ingest_telegram"},
                            {"stage": "deduplicate", "agent": "deduplicate", "config": {"similarity_threshold": 0.9}},
                            {"stage": "normalize", "agent": "normalize_text", "config": {"strip_channel_signatures": True}},
                            {"stage": "format", "agent": "format_post", "config": {"summarize_threshold": 280}},
                            {"stage": "publish", "agent": "publish", "human_gate": True},
                        ],
                    }
                },
            }
            cfg_path.write_text(yaml.safe_dump(cfg_data, allow_unicode=True, sort_keys=False), encoding="utf-8")

            db_path = tmp_dir / "platform.db"
            dash_path = tmp_dir / "dashboard.html"
            app = PlatformApp.from_paths(
                config_path=cfg_path,
                db_path=db_path,
                output_dir=tmp_dir / "out",
                llm_mode=LLMMode.OFFLINE,
                base_dir=tmp_dir,
            )
            app.runner.run_all()
            generate_dashboard(db_path=db_path, output_path=dash_path, config=app.config, registry=app.registry, storage=app.storage)

            conn = sqlite3.connect(str(db_path))
            try:
                item_cnt = conn.execute(
                    "SELECT COUNT(*) FROM items WHERE project = 'temp_selftest_project'"
                ).fetchone()[0]
                run_cnt = conn.execute(
                    "SELECT COUNT(*) FROM runs WHERE project = 'temp_selftest_project'"
                ).fetchone()[0]
            finally:
                conn.close()

            html_text = dash_path.read_text(encoding="utf-8")
            if item_cnt < 1 or run_cnt < 1:
                return SelftestCheckResult(label, False, "داده‌های temp_selftest_project در SQLite ثبت نشدند")
            if "temp_selftest_project" not in html_text:
                return SelftestCheckResult(label, False, "نام temp_selftest_project در داشبورد دیده نشد")
            return SelftestCheckResult(label, True, "پروژه تازه تنها با YAML و با ترتیب مراحل متفاوت اجرا شد")
    except Exception as exc:
        return SelftestCheckResult(label, False, str(exc))


def _check_zero_network(config_path: Path, base_dir: Path) -> SelftestCheckResult:
    label = "بدون شبکه"
    orig_socket = socket.socket
    orig_create_connection = socket.create_connection

    def _blocked_socket(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Network disabled in selftest")

    def _blocked_create_connection(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Network disabled in selftest")

    socket.socket = _blocked_socket  # type: ignore[misc]
    socket.create_connection = _blocked_create_connection  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "platform.db"
            out_dir = tmp_dir / "output"
            dash_path = out_dir / "dashboard.html"
            app = PlatformApp.from_paths(
                config_path=config_path,
                db_path=db_path,
                output_dir=out_dir,
                llm_mode=LLMMode.OFFLINE,
                base_dir=base_dir,
            )
            summaries = app.runner.run_all()
            generate_dashboard(
                db_path=db_path,
                output_path=dash_path,
                config=app.config,
                registry=app.registry,
                storage=app.storage,
            )
            if not summaries or any(s.status == RunStatus.FAILED for s in summaries):
                return SelftestCheckResult(label, False, "اجرا در حالت مسدودسازی شبکه با شکست مواجه شد")
            if not dash_path.is_file() or dash_path.stat().st_size == 0:
                return SelftestCheckResult(label, False, "فایل داشبورد در حالت بدون شبکه تولید نشد")
            return SelftestCheckResult(label, True, "اجرای کامل سکو و داشبورد بدون هیچ اتصال شبکه‌ای انجام شد")
    except Exception as exc:
        return SelftestCheckResult(label, False, str(exc))
    finally:
        socket.socket = orig_socket  # type: ignore[misc]
        socket.create_connection = orig_create_connection  # type: ignore[assignment]


def run_selftest(
    config_path: Path | None = None,
    base_dir: Path | None = None,
) -> list[SelftestCheckResult]:
    """Execute all 6 mandatory self-test checks in isolated temporary directories."""
    resolved_base = base_dir.resolve() if base_dir is not None else Path(__file__).resolve().parent.parent
    resolved_config = (
        config_path.resolve()
        if config_path is not None
        else (resolved_base / "config" / "projects.yaml").resolve()
    )
    return [
        _check_idempotency(resolved_config, resolved_base),
        _check_human_gate(resolved_config, resolved_base),
        _check_no_silent_errors(resolved_config, resolved_base),
        _check_dynamic_new_agent(resolved_base),
        _check_dynamic_new_project(resolved_base),
        _check_zero_network(resolved_config, resolved_base),
    ]
