from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

if TYPE_CHECKING:
    from src.config_loader import AppConfig
    from src.platform.registry import AgentRegistry
    from src.platform.storage import PlatformStorage


TEMPLATE_DIR = Path(__file__).resolve().parent
TEMPLATE_NAME = "template.html"

_URL_PATTERN = re.compile(r"https?://\S+", re.IGNORECASE)
_WS_PATTERN = re.compile(r"\s+")

_RUN_STATUS_META: dict[str, tuple[str, str]] = {
    "success": ("موفق", "pill-ok"),
    "partial": ("نیمه‌موفق", "pill-warn"),
    "failed": ("شکست‌خورده", "pill-err"),
    "running": ("در حال اجرا", "pill-run"),
}

_BUG_STATUS_META: dict[str, tuple[str, str]] = {
    "open": ("باز", "pill-err"),
    "seen": ("دیده‌شده", "pill-warn"),
    "resolved": ("برطرف‌شده", "pill-ok"),
}

_ITEM_STATUS_META: dict[str, tuple[str, str]] = {
    "pending": ("در صف", "pill-neutral"),
    "waiting_approval": ("در انتظار تأیید", "pill-warn"),
    "approved": ("تأییدشده", "pill-run"),
    "published": ("منتشرشده", "pill-ok"),
    "rejected": ("ردشده", "pill-err"),
    "duplicate": ("تکراری", "pill-neutral"),
}


@dataclass(frozen=True)
class RunningRunView:
    id: int
    project: str
    project_display: str
    stage_name: str
    agent_name: str
    started_at: str
    attempts: int


@dataclass(frozen=True)
class LatestRunView:
    id: int
    project: str
    project_display: str
    agent_name: str
    stage_name: str
    status: str
    status_label: str
    status_pill_class: str
    items_processed: int
    items_succeeded: int
    items_failed: int
    attempts: int
    duration_ms: int | None
    started_at: str
    finished_at: str | None


@dataclass(frozen=True)
class ProjectBreakdownView:
    project: str
    display_name: str
    stages: list[str]
    stage_counts: dict[str, int]
    waiting_approval: int
    approved: int
    published: int
    duplicate: int
    rejected: int
    total_items: int


@dataclass(frozen=True)
class ErrorView:
    id: int
    occurred_at: str
    project: str
    agent_name: str
    stage_name: str
    item_key: str | None
    error_code: str
    error_message: str


@dataclass(frozen=True)
class WaitingItemView:
    item_key: str
    project: str
    project_display: str
    current_stage: str
    stage_entered_at: str
    preview: str
    approve_command: str


@dataclass(frozen=True)
class WaitingProjectCommandView:
    project: str
    display_name: str
    waiting_count: int
    publish_stage: str
    approve_command: str
    publish_command: str


@dataclass(frozen=True)
class StuckItemView:
    item_key: str
    project: str
    current_stage: str
    status: str
    status_label: str
    status_pill_class: str
    since_at: str
    minutes_stuck: int


@dataclass(frozen=True)
class StaleRunView:
    id: int
    project: str
    agent_name: str
    stage_name: str
    started_at: str
    minutes_running: int


@dataclass(frozen=True)
class BugView:
    signature: str
    agent_name: str
    error_code: str
    status: str
    status_label: str
    status_pill_class: str
    occurrence_count: int
    last_seen_at: str
    projects_affected: list[str]
    affected_items: list[str]
    scope_label: str
    scope_pill_class: str
    requeue_command: str


@dataclass(frozen=True)
class AgentCatalogView:
    agent_name: str
    description: str
    max_retries: int | None
    projects: list[str]
    total_runs: int
    last_status: str
    last_status_label: str
    last_status_pill_class: str
    last_items_processed: int


@dataclass(frozen=True)
class ApprovalView:
    item_key: str
    project: str
    project_display: str
    current_stage: str
    item_status: str
    item_status_label: str
    item_status_pill_class: str
    approved_at: str
    approved_by: str


@dataclass(frozen=True)
class TotalsView:
    total_items: int
    published: int
    waiting_approval: int
    rejected: int
    open_bugs: int


@dataclass(frozen=True)
class DashboardData:
    generated_at: str
    stuck_item_minutes: int
    stale_run_minutes: int
    totals: TotalsView
    running_runs: list[RunningRunView]
    latest_runs: list[LatestRunView]
    latest_run_projects: list[str]
    project_breakdowns: list[ProjectBreakdownView]
    recent_errors: list[ErrorView]
    waiting_items: list[WaitingItemView]
    waiting_projects: list[str]
    waiting_project_commands: list[WaitingProjectCommandView]
    stuck_items: list[StuckItemView]
    stale_runs: list[StaleRunView]
    bugs: list[BugView]
    bug_counts: dict[str, int]
    default_bug_filter: str
    agents_catalog: list[AgentCatalogView]
    approvals: list[ApprovalView]


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_ts(raw: str | None) -> str:
    dt = _parse_iso_utc(raw)
    if dt is None:
        return raw.strip() if raw else "-"
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _sanitize_text(raw: str) -> str:
    cleaned = _URL_PATTERN.sub("", raw)
    return _WS_PATTERN.sub(" ", cleaned).strip()


def _flatten_payload_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for entry in value:
            if isinstance(entry, str):
                parts.append(entry)
            elif isinstance(entry, dict):
                txt = entry.get("text")
                if isinstance(txt, str):
                    parts.append(txt)
        return " ".join(parts)
    return ""


def _extract_preview(payload_json: str | None) -> str:
    if not payload_json:
        return ""
    try:
        payload = json.loads(payload_json)
    except (ValueError, TypeError):
        return ""
    if not isinstance(payload, dict):
        return ""

    raw_text = ""
    for key in ("title", "final_text", "normalized_text", "clean_text", "text", "raw_text"):
        candidate = _flatten_payload_text(payload.get(key))
        cleaned = _sanitize_text(candidate)
        if cleaned:
            raw_text = cleaned
            break

    if not raw_text:
        return ""
    if len(raw_text) <= 110:
        return raw_text
    trimmed = raw_text[:110].rsplit(" ", 1)[0].strip()
    return f"{trimmed or raw_text[:110]}…"


def _minutes_since(raw: str | None, now: datetime) -> int | None:
    dt = _parse_iso_utc(raw)
    if dt is None:
        return None
    delta_minutes = (now - dt).total_seconds() / 60.0
    if delta_minutes < 0:
        return 0
    return int(delta_minutes)


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {str(row[0]) for row in rows}


def _safe_write_text(target: Path, content: str, staging_dir: Path | None = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_root = staging_dir if staging_dir is not None else Path(tempfile.gettempdir())
    tmp_root.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="dash_", suffix=".tmp", dir=str(tmp_root))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        try:
            os.replace(tmp_path, target)
        except OSError:
            shutil.copyfile(tmp_path, target)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def collect_dashboard_data(
    db_path: Path,
    config: AppConfig | None = None,
    registry: AgentRegistry | None = None,
    stuck_item_minutes: int | None = None,
    stale_run_minutes: int | None = None,
    now_utc: datetime | None = None,
) -> DashboardData:
    now = now_utc.astimezone(timezone.utc) if now_utc is not None else datetime.now(timezone.utc)
    stuck_limit = (
        stuck_item_minutes
        if stuck_item_minutes is not None
        else (config.platform.stuck_item_minutes if config is not None else 60)
    )
    stale_limit = (
        stale_run_minutes
        if stale_run_minutes is not None
        else (config.platform.stale_run_minutes if config is not None else 30)
    )

    config_project_order: list[str] = []
    project_display_map: dict[str, str] = {}
    configured_stages: dict[str, list[str]] = {}
    configured_gated_stage: dict[str, str] = {}
    if config is not None:
        for proj_name, proj_cfg in config.projects.items():
            config_project_order.append(proj_name)
            project_display_map[proj_name] = proj_cfg.display_name or proj_name
            configured_stages[proj_name] = [stage.stage for stage in proj_cfg.pipeline]
            for stage in proj_cfg.pipeline:
                if stage.human_gate:
                    configured_gated_stage[proj_name] = stage.stage

    running_runs: list[RunningRunView] = []
    latest_runs: list[LatestRunView] = []
    latest_run_projects: list[str] = []
    project_breakdowns: list[ProjectBreakdownView] = []
    recent_errors: list[ErrorView] = []
    waiting_items: list[WaitingItemView] = []
    waiting_projects: list[str] = []
    waiting_project_commands: list[WaitingProjectCommandView] = []
    stuck_items: list[StuckItemView] = []
    stale_runs: list[StaleRunView] = []
    bugs: list[BugView] = []
    bug_counts: dict[str, int] = {"open": 0, "seen": 0, "resolved": 0}
    agents_catalog: list[AgentCatalogView] = []
    approvals: list[ApprovalView] = []

    total_items = 0
    total_published = 0
    total_waiting = 0
    total_rejected = 0

    tables: set[str] = set()
    conn: sqlite3.Connection | None = None
    if db_path.exists():
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        tables = _existing_tables(conn)

    try:
        sqlite_projects_set: set[str] = set()
        sqlite_project_order: list[str] = []

        def _record_sqlite_project(proj_name: str) -> None:
            if proj_name and proj_name not in sqlite_projects_set:
                sqlite_projects_set.add(proj_name)
                sqlite_project_order.append(proj_name)

        if conn is not None and "runs" in tables:
            run_rows = conn.execute(
                """
                SELECT id, project, stage_name, agent_name, started_at, attempts
                FROM runs
                WHERE status = 'running'
                ORDER BY started_at DESC, id DESC
                """
            ).fetchall()
            for row in run_rows:
                proj = str(row["project"])
                _record_sqlite_project(proj)
                running_runs.append(
                    RunningRunView(
                        id=int(row["id"]),
                        project=proj,
                        project_display=project_display_map.get(proj, proj),
                        stage_name=str(row["stage_name"]),
                        agent_name=str(row["agent_name"]),
                        started_at=_format_ts(str(row["started_at"])),
                        attempts=int(row["attempts"]),
                    )
                )
                elapsed = _minutes_since(str(row["started_at"]), now)
                if elapsed is not None and elapsed > stale_limit:
                    stale_runs.append(
                        StaleRunView(
                            id=int(row["id"]),
                            project=proj,
                            agent_name=str(row["agent_name"]),
                            stage_name=str(row["stage_name"]),
                            started_at=_format_ts(str(row["started_at"])),
                            minutes_running=elapsed,
                        )
                    )

            latest_rows = conn.execute(
                """
                SELECT r.id, r.project, r.stage_name, r.agent_name, r.status,
                       r.started_at, r.finished_at, r.duration_ms, r.attempts,
                       r.items_processed, r.items_succeeded, r.items_failed
                FROM runs r
                INNER JOIN (
                    SELECT project, agent_name, MAX(id) AS max_id
                    FROM runs
                    GROUP BY project, agent_name
                ) latest ON r.id = latest.max_id
                ORDER BY r.project ASC, r.started_at DESC, r.id DESC
                """
            ).fetchall()
            for row in latest_rows:
                proj = str(row["project"])
                _record_sqlite_project(proj)
                if proj not in latest_run_projects:
                    latest_run_projects.append(proj)
                status_val = str(row["status"])
                label, pill_cls = _RUN_STATUS_META.get(status_val, (status_val, "pill-neutral"))
                latest_runs.append(
                    LatestRunView(
                        id=int(row["id"]),
                        project=proj,
                        project_display=project_display_map.get(proj, proj),
                        agent_name=str(row["agent_name"]),
                        stage_name=str(row["stage_name"]),
                        status=status_val,
                        status_label=label,
                        status_pill_class=pill_cls,
                        items_processed=int(row["items_processed"]),
                        items_succeeded=int(row["items_succeeded"]),
                        items_failed=int(row["items_failed"]),
                        attempts=int(row["attempts"]),
                        duration_ms=int(row["duration_ms"]) if row["duration_ms"] is not None else None,
                        started_at=_format_ts(str(row["started_at"])),
                        finished_at=_format_ts(str(row["finished_at"])) if row["finished_at"] is not None else None,
                    )
                )

            run_proj_rows = conn.execute("SELECT DISTINCT project FROM runs ORDER BY project ASC").fetchall()
            for row in run_proj_rows:
                _record_sqlite_project(str(row["project"]))

            # Active / Registered Agents Catalog from SQLite runs enriched by registry
            agent_agg_rows = conn.execute(
                """
                SELECT r.agent_name,
                       COUNT(*) AS total_runs,
                       r2.status AS last_status,
                       r2.items_processed AS last_items_processed
                FROM runs r
                INNER JOIN (
                    SELECT agent_name, MAX(id) AS max_id
                    FROM runs
                    GROUP BY agent_name
                ) lm ON r.agent_name = lm.agent_name
                INNER JOIN runs r2 ON r2.id = lm.max_id
                GROUP BY r.agent_name
                ORDER BY r.agent_name ASC
                """
            ).fetchall()
            agent_projects_rows = conn.execute(
                "SELECT DISTINCT agent_name, project FROM runs ORDER BY agent_name ASC, project ASC"
            ).fetchall()
            agent_projects_map: dict[str, list[str]] = {}
            for prow in agent_projects_rows:
                agent_projects_map.setdefault(str(prow["agent_name"]), []).append(str(prow["project"]))

            for arow in agent_agg_rows:
                a_name = str(arow["agent_name"])
                description = ""
                max_retries: int | None = None
                if registry is not None and registry.has(a_name):
                    agent_obj = registry.get(a_name)
                    raw_desc = getattr(agent_obj, "description", "")
                    if isinstance(raw_desc, str):
                        description = _sanitize_text(raw_desc)
                    raw_retries = getattr(agent_obj, "max_retries", None)
                    if isinstance(raw_retries, int):
                        max_retries = raw_retries
                l_status = str(arow["last_status"])
                l_label, l_cls = _RUN_STATUS_META.get(l_status, (l_status, "pill-neutral"))
                agents_catalog.append(
                    AgentCatalogView(
                        agent_name=a_name,
                        description=description,
                        max_retries=max_retries,
                        projects=agent_projects_map.get(a_name, []),
                        total_runs=int(arow["total_runs"]),
                        last_status=l_status,
                        last_status_label=l_label,
                        last_status_pill_class=l_cls,
                        last_items_processed=int(arow["last_items_processed"]),
                    )
                )

        item_rows: list[sqlite3.Row] = []
        waiting_counts_by_proj: dict[str, int] = {}
        waiting_stage_by_proj: dict[str, str] = {}
        if conn is not None and "items" in tables:
            item_rows = conn.execute(
                """
                SELECT item_key, project, current_stage, status, payload_json, stage_entered_at, updated_at
                FROM items
                ORDER BY project ASC, item_key ASC
                """
            ).fetchall()
            for row in item_rows:
                proj = str(row["project"])
                _record_sqlite_project(proj)
                status_val = str(row["status"])
                cur_stage = str(row["current_stage"])
                if status_val == "waiting_approval":
                    item_key = str(row["item_key"])
                    if proj not in waiting_projects:
                        waiting_projects.append(proj)
                    waiting_counts_by_proj[proj] = waiting_counts_by_proj.get(proj, 0) + 1
                    waiting_stage_by_proj.setdefault(proj, cur_stage)
                    waiting_items.append(
                        WaitingItemView(
                            item_key=item_key,
                            project=proj,
                            project_display=project_display_map.get(proj, proj),
                            current_stage=cur_stage,
                            stage_entered_at=_format_ts(str(row["stage_entered_at"])),
                            preview=_extract_preview(row["payload_json"]),
                            approve_command=f"python -m src.cli approve {item_key}",
                        )
                    )
                elif status_val in ("pending", "approved"):
                    since_raw = str(row["stage_entered_at"]) if status_val == "pending" else str(row["updated_at"])
                    elapsed_min = _minutes_since(since_raw, now)
                    if elapsed_min is not None and elapsed_min > stuck_limit:
                        s_label, s_cls = _ITEM_STATUS_META.get(status_val, (status_val, "pill-warn"))
                        stuck_items.append(
                            StuckItemView(
                                item_key=str(row["item_key"]),
                                project=proj,
                                current_stage=cur_stage,
                                status=status_val,
                                status_label=s_label,
                                status_pill_class=s_cls,
                                since_at=_format_ts(since_raw),
                                minutes_stuck=elapsed_min,
                            )
                        )

        if conn is not None and "errors" in tables:
            err_proj_rows = conn.execute("SELECT DISTINCT project FROM errors ORDER BY project ASC").fetchall()
            for row in err_proj_rows:
                _record_sqlite_project(str(row["project"]))

            err_rows = conn.execute(
                """
                SELECT id, occurred_at, project, agent_name, stage_name, item_key, error_code, error_message
                FROM errors
                ORDER BY occurred_at DESC, id DESC
                LIMIT 10
                """
            ).fetchall()
            for row in err_rows:
                recent_errors.append(
                    ErrorView(
                        id=int(row["id"]),
                        occurred_at=_format_ts(str(row["occurred_at"])),
                        project=str(row["project"]),
                        agent_name=str(row["agent_name"]),
                        stage_name=str(row["stage_name"]),
                        item_key=str(row["item_key"]) if row["item_key"] is not None else None,
                        error_code=str(row["error_code"]),
                        error_message=_sanitize_text(str(row["error_message"])),
                    )
                )

        if conn is not None and "approvals" in tables and "items" in tables:
            approval_rows = conn.execute(
                """
                SELECT a.item_key, i.project, i.current_stage, i.status AS item_status, a.approved_at, a.approved_by
                FROM approvals a
                JOIN items i ON i.item_key = a.item_key
                ORDER BY a.approved_at DESC, a.id DESC
                LIMIT 200
                """
            ).fetchall()
            for arow in approval_rows:
                proj = str(arow["project"])
                i_status = str(arow["item_status"])
                i_label, i_cls = _ITEM_STATUS_META.get(i_status, (i_status, "pill-neutral"))
                approvals.append(
                    ApprovalView(
                        item_key=str(arow["item_key"]),
                        project=proj,
                        project_display=project_display_map.get(proj, proj),
                        current_stage=str(arow["current_stage"]),
                        item_status=i_status,
                        item_status_label=i_label,
                        item_status_pill_class=i_cls,
                        approved_at=_format_ts(str(arow["approved_at"])),
                        approved_by=str(arow["approved_by"]),
                    )
                )

        # Strict SQLite-only project list: preserve config order for projects present in SQLite,
        # then append any dynamic runtime projects found in SQLite.
        discovered_projects: list[str] = [
            proj for proj in config_project_order if proj in sqlite_projects_set
        ]
        for proj in sqlite_project_order:
            if proj not in discovered_projects:
                discovered_projects.append(proj)

        for proj in waiting_projects:
            pub_stage = configured_gated_stage.get(proj) or waiting_stage_by_proj.get(proj, "publish")
            waiting_project_commands.append(
                WaitingProjectCommandView(
                    project=proj,
                    display_name=project_display_map.get(proj, proj),
                    waiting_count=waiting_counts_by_proj.get(proj, 0),
                    publish_stage=pub_stage,
                    approve_command=f"python -m src.cli approve --project {proj} --all-waiting",
                    publish_command=f"python -m src.cli run-stage --project {proj} --stage {pub_stage}",
                )
            )

        # Build per-project breakdown strictly for projects discovered in SQLite
        for proj in discovered_projects:
            stages: list[str] = list(configured_stages.get(proj, []))
            if conn is not None and "runs" in tables:
                stage_run_rows = conn.execute(
                    "SELECT DISTINCT stage_name FROM runs WHERE project = ? ORDER BY id ASC",
                    (proj,),
                ).fetchall()
                for row in stage_run_rows:
                    st_name = str(row["stage_name"])
                    if st_name and st_name != "done" and st_name not in stages:
                        stages.append(st_name)

            stage_counts: dict[str, int] = {st: 0 for st in stages}
            waiting_cnt = 0
            approved_cnt = 0
            published_cnt = 0
            duplicate_cnt = 0
            rejected_cnt = 0
            proj_total = 0

            for row in item_rows:
                if str(row["project"]) != proj:
                    continue
                proj_total += 1
                st_status = str(row["status"])
                cur_stage = str(row["current_stage"])
                if st_status in ("pending", "waiting_approval", "approved"):
                    if cur_stage and cur_stage != "done":
                        if cur_stage not in stage_counts:
                            stages.append(cur_stage)
                            stage_counts[cur_stage] = 0
                        stage_counts[cur_stage] += 1
                if st_status == "waiting_approval":
                    waiting_cnt += 1
                elif st_status == "approved":
                    approved_cnt += 1
                elif st_status == "published":
                    published_cnt += 1
                elif st_status == "duplicate":
                    duplicate_cnt += 1
                elif st_status == "rejected":
                    rejected_cnt += 1

            total_items += proj_total
            total_published += published_cnt
            total_waiting += waiting_cnt
            total_rejected += rejected_cnt

            project_breakdowns.append(
                ProjectBreakdownView(
                    project=proj,
                    display_name=project_display_map.get(proj, proj),
                    stages=stages,
                    stage_counts=stage_counts,
                    waiting_approval=waiting_cnt,
                    approved=approved_cnt,
                    published=published_cnt,
                    duplicate=duplicate_cnt,
                    rejected=rejected_cnt,
                    total_items=proj_total,
                )
            )

        if conn is not None and "bugs" in tables:
            bug_rows = conn.execute(
                """
                SELECT signature, agent_name, error_code, status, occurrence_count, last_seen_at
                FROM bugs
                ORDER BY
                    CASE status WHEN 'open' THEN 0 WHEN 'seen' THEN 1 ELSE 2 END,
                    last_seen_at DESC,
                    signature ASC
                """
            ).fetchall()

            bug_projects: dict[str, list[str]] = {}
            bug_items: dict[str, list[str]] = {}
            if "errors" in tables:
                err_meta_rows = conn.execute(
                    """
                    SELECT DISTINCT bug_signature, project, item_key
                    FROM errors
                    ORDER BY bug_signature ASC, project ASC, item_key ASC
                    """
                ).fetchall()
                for erow in err_meta_rows:
                    sig = str(erow["bug_signature"])
                    proj = str(erow["project"])
                    ik = str(erow["item_key"]) if erow["item_key"] is not None else None
                    proj_list = bug_projects.setdefault(sig, [])
                    if proj not in proj_list:
                        proj_list.append(proj)
                    if ik is not None:
                        item_list = bug_items.setdefault(sig, [])
                        if ik not in item_list:
                            item_list.append(ik)

            for row in bug_rows:
                sig = str(row["signature"])
                b_status = str(row["status"])
                if b_status in bug_counts:
                    bug_counts[b_status] += 1
                label, pill_cls = _BUG_STATUS_META.get(b_status, (b_status, "pill-neutral"))
                projects_affected = bug_projects.get(sig, [])
                affected_items = bug_items.get(sig, [])
                if len(projects_affected) > 1:
                    scope_label = "چندپروژه‌ای — اشکال ایجنت"
                    scope_cls = "pill-err"
                else:
                    scope_label = "تک‌پروژه‌ای — اشکال داده"
                    scope_cls = "pill-warn"
                bugs.append(
                    BugView(
                        signature=sig,
                        agent_name=str(row["agent_name"]),
                        error_code=str(row["error_code"]),
                        status=b_status,
                        status_label=label,
                        status_pill_class=pill_cls,
                        occurrence_count=int(row["occurrence_count"]),
                        last_seen_at=_format_ts(str(row["last_seen_at"])),
                        projects_affected=projects_affected,
                        affected_items=affected_items,
                        scope_label=scope_label,
                        scope_pill_class=scope_cls,
                        requeue_command=f"python -m src.cli bugs requeue {sig}",
                    )
                )
    finally:
        if conn is not None:
            conn.close()

    default_bug_filter = "open" if bug_counts["open"] > 0 else "all"

    return DashboardData(
        generated_at=now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        stuck_item_minutes=stuck_limit,
        stale_run_minutes=stale_limit,
        totals=TotalsView(
            total_items=total_items,
            published=total_published,
            waiting_approval=total_waiting,
            rejected=total_rejected,
            open_bugs=bug_counts["open"],
        ),
        running_runs=running_runs,
        latest_runs=latest_runs,
        latest_run_projects=latest_run_projects,
        project_breakdowns=project_breakdowns,
        recent_errors=recent_errors,
        waiting_items=waiting_items,
        waiting_projects=waiting_projects,
        waiting_project_commands=waiting_project_commands,
        stuck_items=stuck_items,
        stale_runs=stale_runs,
        bugs=bugs,
        bug_counts=bug_counts,
        default_bug_filter=default_bug_filter,
        agents_catalog=agents_catalog,
        approvals=approvals,
    )


def render_dashboard_html(data: DashboardData) -> str:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(enabled_extensions=("html", "xml"), default_for_string=True),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template(TEMPLATE_NAME)
    return template.render(
        generated_at=data.generated_at,
        stuck_item_minutes=data.stuck_item_minutes,
        stale_run_minutes=data.stale_run_minutes,
        totals=data.totals,
        running_runs=data.running_runs,
        latest_runs=data.latest_runs,
        latest_run_projects=data.latest_run_projects,
        project_breakdowns=data.project_breakdowns,
        recent_errors=data.recent_errors,
        waiting_items=data.waiting_items,
        waiting_projects=data.waiting_projects,
        waiting_project_commands=data.waiting_project_commands,
        stuck_items=data.stuck_items,
        stale_runs=data.stale_runs,
        bugs=data.bugs,
        bug_counts=data.bug_counts,
        default_bug_filter=data.default_bug_filter,
        agents_catalog=data.agents_catalog,
        approvals=data.approvals,
    )


def generate_dashboard(
    db_path: Path,
    output_path: Path,
    config: AppConfig | None = None,
    registry: AgentRegistry | None = None,
    storage: PlatformStorage | None = None,
    stuck_item_minutes: int | None = None,
    stale_run_minutes: int | None = None,
    now_utc: datetime | None = None,
) -> Path:
    data = collect_dashboard_data(
        db_path=db_path,
        config=config,
        registry=registry,
        stuck_item_minutes=stuck_item_minutes,
        stale_run_minutes=stale_run_minutes,
        now_utc=now_utc,
    )
    html = render_dashboard_html(data)
    if storage is not None and hasattr(storage, "atomic_write_text"):
        storage.atomic_write_text(output_path, html)
    else:
        staging = db_path.parent / ".tmp" if db_path.parent.exists() else None
        _safe_write_text(output_path, html, staging_dir=staging)
    return output_path
