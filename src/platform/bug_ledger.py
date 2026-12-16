from __future__ import annotations

from src.platform.models import BugRecord, BugStatus
from src.platform.storage import PlatformStorage


class BugLedger:
    """Deterministic bug grouping, status triage, and surgical requeue."""

    def __init__(self, storage: PlatformStorage) -> None:
        self._storage = storage

    @staticmethod
    def make_signature(agent_name: str, error_code: str) -> str:
        """Build deterministic bug signature excluding project name."""
        return f"{agent_name}:{error_code}"

    def list_bugs(self) -> list[BugRecord]:
        """Return all grouped bugs with dynamically computed project/item impact."""
        return self._storage.list_bugs()

    def get_bug(self, signature: str) -> BugRecord | None:
        """Return a single ``BugRecord`` by signature, or None."""
        return self._storage.get_bug(signature)

    def set_status(self, signature: str, status: BugStatus | str) -> BugRecord:
        """Update human-managed bug status (``open``, ``seen``, or ``resolved``)."""
        resolved_status = status if isinstance(status, BugStatus) else BugStatus(status)
        return self._storage.set_bug_status(signature, resolved_status)

    def requeue_bug(self, signature: str) -> list[str]:
        """Surgically requeue only rejected items linked to ``signature``."""
        return self._storage.requeue_bug(signature)
