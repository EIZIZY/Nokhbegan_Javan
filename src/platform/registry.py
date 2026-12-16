from __future__ import annotations

from typing import Any


class AgentRegistry:
    """Registry mapping agent names to agent instances and retry overrides."""

    def __init__(self) -> None:
        self._agents: dict[str, Any] = {}
        self._max_retries: dict[str, int | None] = {}

    def register(self, agent: Any, *, max_retries: int | None = None) -> None:
        """Register an agent under ``agent.name`` with optional retry override."""
        name = getattr(agent, "name", "")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Registered agent must define a non-empty string 'name'.")
        if max_retries is not None and max_retries < 0:
            raise ValueError("max_retries must be >= 0 when provided.")
        self._agents[name] = agent
        self._max_retries[name] = max_retries

    def get(self, name: str) -> Any:
        """Return the registered agent for ``name`` or raise ``KeyError``."""
        if name not in self._agents:
            raise KeyError(f"Agent '{name}' is not registered.")
        return self._agents[name]

    def has(self, name: str) -> bool:
        """Return True if ``name`` is registered."""
        return name in self._agents

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name in self._agents

    def list_names(self) -> list[str]:
        """Return registered agent names in registration order."""
        return list(self._agents.keys())

    def get_max_retries(self, name: str, default: int = 0) -> int:
        """Resolve effective max_retries for ``name`` (override -> agent -> default)."""
        override = self._max_retries.get(name)
        if override is not None:
            return override
        agent = self.get(name)
        agent_retries = getattr(agent, "max_retries", None)
        if isinstance(agent_retries, int) and agent_retries >= 0:
            return agent_retries
        return default
