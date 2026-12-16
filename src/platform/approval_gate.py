from __future__ import annotations

from src.platform.models import ApprovalGateError, ApprovalRecord, ItemRecord
from src.platform.storage import PlatformStorage


class ApprovalGate:
    """Human-in-the-loop approval ledger and strict gate enforcement."""

    def __init__(self, storage: PlatformStorage) -> None:
        self._storage = storage

    def approve_item(self, item_key: str, approved_by: str = "human") -> ItemRecord:
        """Approve a single waiting item and record audit entry in ``approvals``."""
        try:
            return self._storage.approve_item(item_key, approved_by=approved_by)
        except (KeyError, ValueError) as exc:
            raise ApprovalGateError(str(exc)) from exc

    def approve_all_waiting(
        self,
        project: str | None = None,
        approved_by: str = "human",
    ) -> list[str]:
        """Approve all ``waiting_approval`` items, optionally scoped to ``project``."""
        return self._storage.approve_all_waiting(project=project, approved_by=approved_by)

    def is_approved(self, item_key: str) -> bool:
        """Return True iff ``item_key`` has an explicit record in ``approvals``."""
        return self._storage.is_approved(item_key)

    def assert_approved(self, item_key: str) -> None:
        """Raise ``ApprovalGateError`` if ``item_key`` lacks an explicit approval record."""
        if not self._storage.is_approved(item_key):
            raise ApprovalGateError(
                f"Item '{item_key}' has not been approved by a human operator."
            )

    def list_approvals(
        self,
        project: str | None = None,
        limit: int = 200,
    ) -> list[ApprovalRecord]:
        """Return approval audit records, optionally filtered by ``project``."""
        return self._storage.list_approvals(project=project, limit=limit)
