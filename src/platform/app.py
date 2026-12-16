from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from src.config_loader import AppConfig, load_config
from src.llm.base import LLMClient
from src.llm.deterministic import DeterministicLLM
from src.llm.gemini import GeminiLLMClient
from src.platform.approval_gate import ApprovalGate
from src.platform.bug_ledger import BugLedger
from src.platform.models import LLMMode
from src.platform.registry import AgentRegistry
from src.platform.runner import PipelineRunner
from src.platform.storage import PlatformStorage


def _build_llm_client(mode: LLMMode) -> LLMClient:
    if mode == LLMMode.OFFLINE:
        return DeterministicLLM()
    if mode == LLMMode.REAL:
        return GeminiLLMClient()
    raise ValueError(f"Unsupported LLM mode: {mode!r}")


class PlatformApp:
    """Dependency-injection container wiring platform config, storage, and runner."""

    def __init__(
        self,
        *,
        config: AppConfig,
        storage: PlatformStorage,
        registry: AgentRegistry,
        llm_client: LLMClient,
        bug_ledger: BugLedger,
        approval_gate: ApprovalGate,
        runner: PipelineRunner,
    ) -> None:
        self.config = config
        self.storage = storage
        self.registry = registry
        self.llm_client = llm_client
        self.bug_ledger = bug_ledger
        self.approval_gate = approval_gate
        self.runner = runner

    @classmethod
    def from_paths(
        cls,
        config_path: Path,
        db_path: Path,
        output_dir: Path | None = None,
        llm_mode: LLMMode | str = LLMMode.OFFLINE,
        base_dir: Path | None = None,
        registry: AgentRegistry | None = None,
        llm_client: LLMClient | None = None,
    ) -> PlatformApp:
        """Construct an isolated ``PlatformApp`` wired from filesystem paths."""
        resolved_mode = llm_mode if isinstance(llm_mode, LLMMode) else LLMMode(llm_mode)
        resolved_registry = registry
        if resolved_registry is None:
            from src.agents import register_builtin_agents

            resolved_registry = register_builtin_agents(AgentRegistry())

        config = load_config(
            config_path=config_path,
            registry=resolved_registry,
            base_dir=base_dir,
        )
        if output_dir is not None:
            resolved_out_root = Path(output_dir).resolve()
            updated_projects = {
                name: replace(
                    project,
                    output_dir=(resolved_out_root / project.name).resolve(),
                )
                for name, project in config.projects.items()
            }
            config = replace(config, projects=updated_projects)

        storage = PlatformStorage(Path(db_path).resolve())
        resolved_llm = llm_client if llm_client is not None else _build_llm_client(resolved_mode)
        bug_ledger = BugLedger(storage)
        approval_gate = ApprovalGate(storage)
        runner = PipelineRunner(
            config=config,
            storage=storage,
            registry=resolved_registry,
            llm_client=resolved_llm,
            bug_ledger=bug_ledger,
            approval_gate=approval_gate,
        )
        return cls(
            config=config,
            storage=storage,
            registry=resolved_registry,
            llm_client=resolved_llm,
            bug_ledger=bug_ledger,
            approval_gate=approval_gate,
            runner=runner,
        )
