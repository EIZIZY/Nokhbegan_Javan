from __future__ import annotations

import errno
import json
import os
import sqlite3
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from src.platform.models import (
    ApprovalRecord,
    BugRecord,
    BugStatus,
    ItemRecord,
    ItemStatus,
    RunStatus,
    RunSummary,
    utc_now_iso,
)

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS items (
    item_key TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_item_id TEXT NOT NULL,
    current_stage TEXT NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    content_hash TEXT,
    duplicate_of TEXT,
    failed_stage TEXT,
    failed_bug_signature TEXT,
    stage_entered_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL,
    stage_name TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms INTEGER,
    attempts INTEGER NOT NULL DEFAULT 1,
    items_processed INTEGER NOT NULL DEFAULT 0,
    items_succeeded INTEGER NOT NULL DEFAULT 0,
    items_failed INTEGER NOT NULL DEFAULT 0,
    error_summary TEXT
);

CREATE TABLE IF NOT EXISTS bugs (
    signature TEXT PRIMARY KEY,
    agent_name TEXT NOT NULL,
    error_code TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    occurrence_count INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    bug_signature TEXT NOT NULL REFERENCES bugs(signature),
    project TEXT NOT NULL,
    stage_name TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    item_key TEXT,
    error_code TEXT NOT NULL,
    error_message TEXT NOT NULL,
    occurred_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_key TEXT NOT NULL UNIQUE REFERENCES items(item_key),
    approved_at TEXT NOT NULL,
    approved_by TEXT NOT NULL DEFAULT 'human'
);

CREATE INDEX IF NOT EXISTS idx_items_proj_stage_status ON items(project, current_stage, status);
CREATE INDEX IF NOT EXISTS idx_items_proj_hash ON items(project, content_hash);
CREATE INDEX IF NOT EXISTS idx_items_bug_sig ON items(failed_bug_signature);
CREATE INDEX IF NOT EXISTS idx_errors_sig ON errors(bug_signature);
CREATE INDEX IF NOT EXISTS idx_errors_time ON errors(occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_proj_agent ON runs(project, agent_name, started_at DESC);
"""


class PlatformStorage:
    """ACID SQLite repository and crash-safe atomic text writer."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def initialize(self) -> None:
        """Create schema tables and indexes if absent."""
        conn = self._connect()
        try:
            conn.executescript(SCHEMA_SQL)
            conn.commit()
        finally:
            conn.close()

    def close(self) -> None:
        """No-op close hook; connections are closed after each operation."""

    def atomic_write_text(self, target: Path, content: str) -> None:
        """Atomically write UTF-8 text via a temp file staged outside output directories."""
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_dir = self.db_path.parent / ".tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=tmp_dir,
                prefix=".stage_",
                suffix=".tmp",
                delete=False,
                newline="\n",
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())

            replaced = False
            for attempt in range(5):
                try:
                    os.replace(tmp_path, target)
                    replaced = True
                    break
                except PermissionError:
                    if attempt < 4:
                        time.sleep(0.05)
                except OSError as exc:
                    if exc.errno != errno.EXDEV:
                        raise
                    break

            if not replaced:
                with open(target, "w", encoding="utf-8", newline="\n") as dst:
                    dst.write(content)
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> ItemRecord:
        raw_payload = json.loads(row["payload_json"])
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        return ItemRecord(
            item_key=str(row["item_key"]),
            project=str(row["project"]),
            source_id=str(row["source_id"]),
            source_item_id=str(row["source_item_id"]),
            current_stage=str(row["current_stage"]),
            status=ItemStatus(str(row["status"])),
            payload=payload,
            content_hash=row["content_hash"],
            duplicate_of=row["duplicate_of"],
            failed_stage=row["failed_stage"],
            failed_bug_signature=row["failed_bug_signature"],
            stage_entered_at=str(row["stage_entered_at"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _upsert_bug_tx(
        conn: sqlite3.Connection,
        *,
        signature: str,
        agent_name: str,
        error_code: str,
        occurred_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO bugs (
                signature, agent_name, error_code, status,
                occurrence_count, first_seen_at, last_seen_at
            )
            VALUES (?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT(signature) DO UPDATE SET
                occurrence_count = bugs.occurrence_count + 1,
                last_seen_at = excluded.last_seen_at,
                status = CASE
                    WHEN bugs.status = 'resolved' THEN 'open'
                    ELSE bugs.status
                END
            """,
            (signature, agent_name, error_code, BugStatus.OPEN.value, occurred_at, occurred_at),
        )

    @staticmethod
    def _insert_error_tx(
        conn: sqlite3.Connection,
        *,
        run_id: int,
        bug_signature: str,
        project: str,
        stage_name: str,
        agent_name: str,
        item_key: str | None,
        error_code: str,
        error_message: str,
        occurred_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO errors (
                run_id, bug_signature, project, stage_name, agent_name,
                item_key, error_code, error_message, occurred_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                bug_signature,
                project,
                stage_name,
                agent_name,
                item_key,
                error_code,
                error_message,
                occurred_at,
            ),
        )

    def get_item(self, item_key: str) -> ItemRecord | None:
        """Fetch one item by ``item_key`` or return None."""
        with self._read() as conn:
            row = conn.execute(
                "SELECT * FROM items WHERE item_key = ?",
                (item_key,),
            ).fetchone()
            return self._row_to_item(row) if row is not None else None

    def list_items_for_stage(
        self,
        project: str,
        stage_name: str,
        status: ItemStatus = ItemStatus.PENDING,
    ) -> list[ItemRecord]:
        """Return items queued at ``stage_name`` with ``status`` in deterministic order."""
        with self._read() as conn:
            rows = conn.execute(
                """
                SELECT * FROM items
                WHERE project = ? AND current_stage = ? AND status = ?
                ORDER BY created_at ASC, item_key ASC
                """,
                (project, stage_name, status.value),
            ).fetchall()
            return [self._row_to_item(row) for row in rows]

    def list_approved_items_for_stage(
        self,
        project: str,
        stage_name: str,
    ) -> list[ItemRecord]:
        """Return approved items backed by an explicit record in ``approvals``."""
        with self._read() as conn:
            rows = conn.execute(
                """
                SELECT i.* FROM items i
                WHERE i.project = ?
                  AND i.current_stage = ?
                  AND i.status = ?
                  AND EXISTS (
                      SELECT 1 FROM approvals a WHERE a.item_key = i.item_key
                  )
                ORDER BY i.created_at ASC, i.item_key ASC
                """,
                (project, stage_name, ItemStatus.APPROVED.value),
            ).fetchall()
            return [self._row_to_item(row) for row in rows]

    def list_dedup_candidates(
        self,
        project: str,
        exclude_item_key: str | None = None,
    ) -> list[ItemRecord]:
        """Return non-rejected, non-duplicate items in ``project`` with computed hashes."""
        with self._read() as conn:
            rows = conn.execute(
                """
                SELECT * FROM items
                WHERE project = ?
                  AND status NOT IN (?, ?)
                  AND content_hash IS NOT NULL
                  AND (? IS NULL OR item_key != ?)
                ORDER BY created_at ASC, item_key ASC
                """,
                (
                    project,
                    ItemStatus.REJECTED.value,
                    ItemStatus.DUPLICATE.value,
                    exclude_item_key,
                    exclude_item_key,
                ),
            ).fetchall()
            return [self._row_to_item(row) for row in rows]

    def count_project_items(self, project: str) -> int:
        """Return total number of items stored for ``project``."""
        with self._read() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM items WHERE project = ?",
                (project,),
            ).fetchone()
            return int(row["cnt"]) if row is not None else 0

    def count_project_rejected_items(self, project: str) -> int:
        """Return total number of rejected items stored for ``project``."""
        with self._read() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM items WHERE project = ? AND status = ?",
                (project, ItemStatus.REJECTED.value),
            ).fetchone()
            return int(row["cnt"]) if row is not None else 0

    def list_items_by_project(self, project: str) -> list[ItemRecord]:
        """Return all items belonging to ``project``."""
        with self._read() as conn:
            rows = conn.execute(
                "SELECT * FROM items WHERE project = ? ORDER BY created_at ASC, item_key ASC",
                (project,),
            ).fetchall()
            return [self._row_to_item(row) for row in rows]

    def upsert_ingested_success(
        self,
        *,
        item_key: str,
        project: str,
        source_id: str,
        source_item_id: str,
        next_stage: str,
        next_status: ItemStatus,
        payload: dict[str, Any],
    ) -> None:
        """Atomically persist a newly ingested (or requeued) valid item."""
        now = utc_now_iso()
        payload_json = json.dumps(payload, ensure_ascii=False)
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO items (
                    item_key, project, source_id, source_item_id,
                    current_stage, status, payload_json,
                    content_hash, duplicate_of, failed_stage, failed_bug_signature,
                    stage_entered_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, ?, ?, ?)
                ON CONFLICT(item_key) DO UPDATE SET
                    current_stage = excluded.current_stage,
                    status = excluded.status,
                    payload_json = excluded.payload_json,
                    failed_stage = NULL,
                    failed_bug_signature = NULL,
                    stage_entered_at = excluded.stage_entered_at,
                    updated_at = excluded.updated_at
                """,
                (
                    item_key,
                    project,
                    source_id,
                    source_item_id,
                    next_stage,
                    next_status.value,
                    payload_json,
                    now,
                    now,
                    now,
                ),
            )

    def upsert_ingested_rejection(
        self,
        *,
        run_id: int,
        project: str,
        stage_name: str,
        agent_name: str,
        item_key: str,
        source_id: str,
        source_item_id: str,
        payload: dict[str, Any],
        error_code: str,
        error_message: str,
    ) -> str:
        """Atomically persist a rejected source item, error row, and bug upsert."""
        now = utc_now_iso()
        signature = f"{agent_name}:{error_code}"
        payload_json = json.dumps(payload, ensure_ascii=False)
        with self._tx() as conn:
            self._upsert_bug_tx(
                conn,
                signature=signature,
                agent_name=agent_name,
                error_code=error_code,
                occurred_at=now,
            )
            conn.execute(
                """
                INSERT INTO items (
                    item_key, project, source_id, source_item_id,
                    current_stage, status, payload_json,
                    content_hash, duplicate_of, failed_stage, failed_bug_signature,
                    stage_entered_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?)
                ON CONFLICT(item_key) DO UPDATE SET
                    current_stage = excluded.current_stage,
                    status = excluded.status,
                    payload_json = excluded.payload_json,
                    failed_stage = excluded.failed_stage,
                    failed_bug_signature = excluded.failed_bug_signature,
                    stage_entered_at = excluded.stage_entered_at,
                    updated_at = excluded.updated_at
                """,
                (
                    item_key,
                    project,
                    source_id,
                    source_item_id,
                    stage_name,
                    ItemStatus.REJECTED.value,
                    payload_json,
                    stage_name,
                    signature,
                    now,
                    now,
                    now,
                ),
            )
            self._insert_error_tx(
                conn,
                run_id=run_id,
                bug_signature=signature,
                project=project,
                stage_name=stage_name,
                agent_name=agent_name,
                item_key=item_key,
                error_code=error_code,
                error_message=error_message,
                occurred_at=now,
            )
        return signature

    def commit_item_success(
        self,
        *,
        item_key: str,
        next_stage: str,
        next_status: ItemStatus,
        payload: dict[str, Any],
        content_hash: str | None = None,
        duplicate_of: str | None = None,
    ) -> None:
        """Atomically advance an item after a successful stage execution."""
        now = utc_now_iso()
        payload_json = json.dumps(payload, ensure_ascii=False)
        with self._tx() as conn:
            conn.execute(
                """
                UPDATE items
                SET current_stage = ?,
                    status = ?,
                    payload_json = ?,
                    content_hash = COALESCE(?, content_hash),
                    duplicate_of = ?,
                    failed_stage = NULL,
                    failed_bug_signature = NULL,
                    stage_entered_at = ?,
                    updated_at = ?
                WHERE item_key = ?
                """,
                (
                    next_stage,
                    next_status.value,
                    payload_json,
                    content_hash,
                    duplicate_of,
                    now,
                    now,
                    item_key,
                ),
            )

    def commit_item_rejection(
        self,
        *,
        run_id: int,
        project: str,
        stage_name: str,
        agent_name: str,
        item_key: str,
        error_code: str,
        error_message: str,
    ) -> str:
        """Atomically reject an item, record error row, and upsert/reopen bug."""
        now = utc_now_iso()
        signature = f"{agent_name}:{error_code}"
        with self._tx() as conn:
            self._upsert_bug_tx(
                conn,
                signature=signature,
                agent_name=agent_name,
                error_code=error_code,
                occurred_at=now,
            )
            conn.execute(
                """
                UPDATE items
                SET status = ?,
                    failed_stage = ?,
                    failed_bug_signature = ?,
                    updated_at = ?
                WHERE item_key = ?
                """,
                (
                    ItemStatus.REJECTED.value,
                    stage_name,
                    signature,
                    now,
                    item_key,
                ),
            )
            self._insert_error_tx(
                conn,
                run_id=run_id,
                bug_signature=signature,
                project=project,
                stage_name=stage_name,
                agent_name=agent_name,
                item_key=item_key,
                error_code=error_code,
                error_message=error_message,
                occurred_at=now,
            )
        return signature

    def create_run(self, project: str, stage_name: str, agent_name: str) -> int:
        """Insert a new ``running`` row in ``runs`` and return its ID."""
        started_at = utc_now_iso()
        with self._tx() as conn:
            cursor = conn.execute(
                """
                INSERT INTO runs (project, stage_name, agent_name, status, started_at, attempts)
                VALUES (?, ?, ?, ?, ?, 1)
                """,
                (project, stage_name, agent_name, RunStatus.RUNNING.value, started_at),
            )
            return int(cursor.lastrowid)

    def finish_run(
        self,
        run_id: int,
        *,
        project: str,
        status: RunStatus,
        attempts: int,
        items_processed: int,
        items_succeeded: int,
        items_failed: int,
        items_duplicated: int = 0,
        error_summary: str | None = None,
    ) -> RunSummary:
        """Finalize a run row and return its ``RunSummary``."""
        finished_at = utc_now_iso()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT started_at, stage_name, agent_name FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Run {run_id} not found.")
            started_at = str(row["started_at"])
            duration_ms = self._compute_duration_ms(started_at, finished_at)
            conn.execute(
                """
                UPDATE runs
                SET status = ?,
                    finished_at = ?,
                    duration_ms = ?,
                    attempts = ?,
                    items_processed = ?,
                    items_succeeded = ?,
                    items_failed = ?,
                    error_summary = ?
                WHERE id = ?
                """,
                (
                    status.value,
                    finished_at,
                    duration_ms,
                    attempts,
                    items_processed,
                    items_succeeded,
                    items_failed,
                    error_summary,
                    run_id,
                ),
            )
            total_items_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM items WHERE project = ?",
                (project,),
            ).fetchone()
            rejected_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM items WHERE project = ? AND status = ?",
                (project, ItemStatus.REJECTED.value),
            ).fetchone()
            return RunSummary(
                run_id=run_id,
                project=project,
                stage_name=str(row["stage_name"]),
                agent_name=str(row["agent_name"]),
                status=status,
                started_at=started_at,
                finished_at=finished_at,
                duration_ms=duration_ms,
                attempts=attempts,
                items_processed=items_processed,
                items_succeeded=items_succeeded,
                items_failed=items_failed,
                error_summary=error_summary,
                items_duplicated=items_duplicated,
                total_project_items=int(total_items_row["cnt"]) if total_items_row else 0,
                total_project_rejected=int(rejected_row["cnt"]) if rejected_row else 0,
            )

    def record_run_crash(
        self,
        *,
        run_id: int,
        project: str,
        stage_name: str,
        agent_name: str,
        attempts: int,
        items_processed: int,
        items_succeeded: int,
        items_failed: int,
        items_duplicated: int,
        item_key: str | None,
        error_code: str,
        error_message: str,
    ) -> RunSummary:
        """Atomically record a run crash error, bug upsert/reopen, and failed run state."""
        now = utc_now_iso()
        signature = f"{agent_name}:{error_code}"
        error_summary = f"{error_code}: {error_message}"
        with self._tx() as conn:
            row = conn.execute(
                "SELECT started_at FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Run {run_id} not found.")
            started_at = str(row["started_at"])
            duration_ms = self._compute_duration_ms(started_at, now)

            self._upsert_bug_tx(
                conn,
                signature=signature,
                agent_name=agent_name,
                error_code=error_code,
                occurred_at=now,
            )
            self._insert_error_tx(
                conn,
                run_id=run_id,
                bug_signature=signature,
                project=project,
                stage_name=stage_name,
                agent_name=agent_name,
                item_key=item_key,
                error_code=error_code,
                error_message=error_message,
                occurred_at=now,
            )
            conn.execute(
                """
                UPDATE runs
                SET status = ?,
                    finished_at = ?,
                    duration_ms = ?,
                    attempts = ?,
                    items_processed = ?,
                    items_succeeded = ?,
                    items_failed = ?,
                    error_summary = ?
                WHERE id = ?
                """,
                (
                    RunStatus.FAILED.value,
                    now,
                    duration_ms,
                    attempts,
                    items_processed,
                    items_succeeded,
                    items_failed,
                    error_summary,
                    run_id,
                ),
            )
            total_items_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM items WHERE project = ?",
                (project,),
            ).fetchone()
            rejected_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM items WHERE project = ? AND status = ?",
                (project, ItemStatus.REJECTED.value),
            ).fetchone()
            return RunSummary(
                run_id=run_id,
                project=project,
                stage_name=stage_name,
                agent_name=agent_name,
                status=RunStatus.FAILED,
                started_at=started_at,
                finished_at=now,
                duration_ms=duration_ms,
                attempts=attempts,
                items_processed=items_processed,
                items_succeeded=items_succeeded,
                items_failed=items_failed,
                error_summary=error_summary,
                items_duplicated=items_duplicated,
                total_project_items=int(total_items_row["cnt"]) if total_items_row else 0,
                total_project_rejected=int(rejected_row["cnt"]) if rejected_row else 0,
            )

    def _hydrate_bug(self, conn: sqlite3.Connection, row: sqlite3.Row) -> BugRecord:
        signature = str(row["signature"])
        proj_rows = conn.execute(
            """
            SELECT DISTINCT project FROM errors
            WHERE bug_signature = ?
            ORDER BY project ASC
            """,
            (signature,),
        ).fetchall()
        item_rows = conn.execute(
            """
            SELECT DISTINCT item_key FROM errors
            WHERE bug_signature = ? AND item_key IS NOT NULL
            ORDER BY item_key ASC
            """,
            (signature,),
        ).fetchall()
        return BugRecord(
            signature=signature,
            agent_name=str(row["agent_name"]),
            error_code=str(row["error_code"]),
            status=BugStatus(str(row["status"])),
            occurrence_count=int(row["occurrence_count"]),
            first_seen_at=str(row["first_seen_at"]),
            last_seen_at=str(row["last_seen_at"]),
            projects_affected=[str(r["project"]) for r in proj_rows],
            affected_items=[str(r["item_key"]) for r in item_rows],
        )

    def list_bugs(self) -> list[BugRecord]:
        """Return all bugs ordered by most recently seen first."""
        with self._read() as conn:
            rows = conn.execute(
                "SELECT * FROM bugs ORDER BY last_seen_at DESC, signature ASC"
            ).fetchall()
            return [self._hydrate_bug(conn, row) for row in rows]

    def get_bug(self, signature: str) -> BugRecord | None:
        """Return a single ``BugRecord`` or None if absent."""
        with self._read() as conn:
            row = conn.execute(
                "SELECT * FROM bugs WHERE signature = ?",
                (signature,),
            ).fetchone()
            return self._hydrate_bug(conn, row) if row is not None else None

    def set_bug_status(self, signature: str, status: BugStatus) -> BugRecord:
        """Update human-managed bug triage status."""
        with self._tx() as conn:
            cursor = conn.execute(
                "UPDATE bugs SET status = ? WHERE signature = ?",
                (status.value, signature),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Bug signature '{signature}' not found.")
            row = conn.execute(
                "SELECT * FROM bugs WHERE signature = ?",
                (signature,),
            ).fetchone()
            assert row is not None
            return self._hydrate_bug(conn, row)

    def requeue_bug(self, signature: str) -> list[str]:
        """Surgically requeue ONLY rejected items linked to ``signature``."""
        now = utc_now_iso()
        with self._tx() as conn:
            bug_exists = conn.execute(
                "SELECT 1 FROM bugs WHERE signature = ?",
                (signature,),
            ).fetchone()
            if bug_exists is None:
                raise KeyError(f"Bug signature '{signature}' not found.")

            rows = conn.execute(
                """
                SELECT item_key FROM items
                WHERE status = ? AND failed_bug_signature = ? AND failed_stage IS NOT NULL
                ORDER BY item_key ASC
                """,
                (ItemStatus.REJECTED.value, signature),
            ).fetchall()
            item_keys = [str(r["item_key"]) for r in rows]
            if not item_keys:
                return []

            conn.execute(
                """
                UPDATE items
                SET current_stage = failed_stage,
                    status = ?,
                    failed_bug_signature = NULL,
                    stage_entered_at = ?,
                    updated_at = ?
                WHERE status = ?
                  AND failed_bug_signature = ?
                  AND failed_stage IS NOT NULL
                """,
                (
                    ItemStatus.PENDING.value,
                    now,
                    now,
                    ItemStatus.REJECTED.value,
                    signature,
                ),
            )
            return item_keys

    def approve_item(self, item_key: str, approved_by: str = "human") -> ItemRecord:
        """Record human approval for a single waiting item and unlock it."""
        now = utc_now_iso()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM items WHERE item_key = ?",
                (item_key,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Item '{item_key}' not found.")

            current_status = ItemStatus(str(row["status"]))
            if current_status not in (ItemStatus.WAITING_APPROVAL, ItemStatus.APPROVED):
                raise ValueError(
                    f"Item '{item_key}' cannot be approved from status '{current_status.value}'."
                )

            conn.execute(
                """
                INSERT INTO approvals (item_key, approved_at, approved_by)
                VALUES (?, ?, ?)
                ON CONFLICT(item_key) DO NOTHING
                """,
                (item_key, now, approved_by),
            )
            if current_status == ItemStatus.WAITING_APPROVAL:
                conn.execute(
                    """
                    UPDATE items
                    SET status = ?, updated_at = ?
                    WHERE item_key = ?
                    """,
                    (ItemStatus.APPROVED.value, now, item_key),
                )

            updated = conn.execute(
                "SELECT * FROM items WHERE item_key = ?",
                (item_key,),
            ).fetchone()
            assert updated is not None
            return self._row_to_item(updated)

    def approve_all_waiting(
        self,
        project: str | None = None,
        approved_by: str = "human",
    ) -> list[str]:
        """Approve all ``waiting_approval`` items (optionally filtered by ``project``)."""
        now = utc_now_iso()
        with self._tx() as conn:
            if project is not None:
                rows = conn.execute(
                    """
                    SELECT item_key FROM items
                    WHERE project = ? AND status = ?
                    ORDER BY created_at ASC, item_key ASC
                    """,
                    (project, ItemStatus.WAITING_APPROVAL.value),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT item_key FROM items
                    WHERE status = ?
                    ORDER BY created_at ASC, item_key ASC
                    """,
                    (ItemStatus.WAITING_APPROVAL.value,),
                ).fetchall()

            item_keys = [str(r["item_key"]) for r in rows]
            for item_key in item_keys:
                conn.execute(
                    """
                    INSERT INTO approvals (item_key, approved_at, approved_by)
                    VALUES (?, ?, ?)
                    ON CONFLICT(item_key) DO NOTHING
                    """,
                    (item_key, now, approved_by),
                )
                conn.execute(
                    """
                    UPDATE items
                    SET status = ?, updated_at = ?
                    WHERE item_key = ? AND status = ?
                    """,
                    (
                        ItemStatus.APPROVED.value,
                        now,
                        item_key,
                        ItemStatus.WAITING_APPROVAL.value,
                    ),
                )
            return item_keys

    def is_approved(self, item_key: str) -> bool:
        """Return True iff ``item_key`` has an explicit entry in ``approvals``."""
        with self._read() as conn:
            row = conn.execute(
                "SELECT 1 FROM approvals WHERE item_key = ?",
                (item_key,),
            ).fetchone()
            return row is not None

    def list_approvals(
        self,
        project: str | None = None,
        limit: int = 200,
    ) -> list[ApprovalRecord]:
        """Return recent human approval audit records, optionally filtered by project."""
        if limit <= 0:
            return []
        with self._read() as conn:
            if project is not None:
                rows = conn.execute(
                    """
                    SELECT a.item_key, i.project, i.current_stage, i.status,
                           a.approved_at, a.approved_by
                    FROM approvals a
                    JOIN items i ON i.item_key = a.item_key
                    WHERE i.project = ?
                    ORDER BY a.approved_at DESC, a.id DESC
                    LIMIT ?
                    """,
                    (project, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT a.item_key, i.project, i.current_stage, i.status,
                           a.approved_at, a.approved_by
                    FROM approvals a
                    JOIN items i ON i.item_key = a.item_key
                    ORDER BY a.approved_at DESC, a.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [
                ApprovalRecord(
                    item_key=str(r["item_key"]),
                    project=str(r["project"]),
                    current_stage=str(r["current_stage"]),
                    item_status=ItemStatus(str(r["status"])),
                    approved_at=str(r["approved_at"]),
                    approved_by=str(r["approved_by"]),
                )
                for r in rows
            ]

    @staticmethod
    def _compute_duration_ms(started_at: str, finished_at: str) -> int:
        start_dt = datetime.fromisoformat(started_at)
        end_dt = datetime.fromisoformat(finished_at)
        delta_ms = int((end_dt - start_dt).total_seconds() * 1000)
        return max(0, delta_ms)
