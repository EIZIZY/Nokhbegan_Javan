from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from src.llm.base import LLMClient
    from src.platform.approval_gate import ApprovalGate
    from src.platform.storage import PlatformStorage


def utc_now_iso() -> str:
    """Return the current UTC timestamp formatted as ISO-8601."""
    return datetime.now(timezone.utc).isoformat()


class ItemStatus(str, Enum):
    """Lifecycle states for a pipeline item."""

    PENDING = "pending"
    WAITING_APPROVAL = "waiting_approval"
    APPROVED = "approved"
    PUBLISHED = "published"
    REJECTED = "rejected"
    DUPLICATE = "duplicate"


class RunStatus(str, Enum):
    """Execution states for a stage run."""

    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"


class BugStatus(str, Enum):
    """Human-managed triage states for grouped bugs."""

    OPEN = "open"
    SEEN = "seen"
    RESOLVED = "resolved"


class LLMMode(str, Enum):
    """Supported LLM execution modes."""

    OFFLINE = "offline"
    REAL = "real"


class ItemRejectionError(Exception):
    """Deterministic item-level validation/data error (no retries)."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"{error_code}: {message}")


class ApprovalGateError(Exception):
    """Raised when an unapproved item attempts to cross a human-gated boundary."""


@dataclass(frozen=True, slots=True)
class ItemRecord:
    """Domain representation of a row in the ``items`` table."""

    item_key: str
    project: str
    source_id: str
    source_item_id: str
    current_stage: str
    status: ItemStatus
    payload: dict[str, Any]
    content_hash: str | None
    duplicate_of: str | None
    failed_stage: str | None
    failed_bug_signature: str | None
    stage_entered_at: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class SourceItemDraft:
    """Draft item emitted by a source ingestion agent."""

    source_id: str
    source_item_id: str
    payload: dict[str, Any]
    rejection: ItemRejectionError | None = None


@dataclass(frozen=True, slots=True)
class AgentResult:
    """Result returned by an item-processing agent."""

    outcome: Literal["ok", "duplicate"] = "ok"
    payload: dict[str, Any] = field(default_factory=dict)
    content_hash: str | None = None
    duplicate_of: str | None = None
    output_path: str | None = None


@dataclass(frozen=True, slots=True)
class AgentContext:
    """Execution context passed to pure worker agents."""

    project: str
    stage_name: str
    stage_config: dict[str, Any]
    output_dir: Path
    base_dir: Path
    llm_client: LLMClient
    storage: PlatformStorage
    approval_gate: ApprovalGate


@dataclass(frozen=True, slots=True)
class RunSummary:
    """Summary of a completed or failed stage run."""

    run_id: int
    project: str
    stage_name: str
    agent_name: str
    status: RunStatus
    started_at: str
    finished_at: str | None
    duration_ms: int | None
    attempts: int
    items_processed: int
    items_succeeded: int
    items_failed: int
    error_summary: str | None = None
    items_duplicated: int = 0
    total_project_items: int = 0
    total_project_rejected: int = 0


@dataclass(frozen=True, slots=True)
class BugRecord:
    """Aggregated view of a grouped bug from ``bugs`` and ``errors``."""

    signature: str
    agent_name: str
    error_code: str
    status: BugStatus
    occurrence_count: int
    first_seen_at: str
    last_seen_at: str
    projects_affected: list[str] = field(default_factory=list)
    affected_items: list[str] = field(default_factory=list)

    @property
    def is_multi_project(self) -> bool:
        """Return True when the bug has occurred across 2 or more projects."""
        return len(self.projects_affected) > 1


@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    """Audit record joining ``approvals`` with current item metadata."""

    item_key: str
    project: str
    current_stage: str
    item_status: ItemStatus
    approved_at: str
    approved_by: str
