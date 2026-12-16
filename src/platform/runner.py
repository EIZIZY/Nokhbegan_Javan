from __future__ import annotations

from src.config_loader import AppConfig, ProjectConfig, StageConfig
from src.llm.base import LLMClient
from src.platform.approval_gate import ApprovalGate
from src.platform.bug_ledger import BugLedger
from src.platform.models import (
    AgentContext,
    ApprovalGateError,
    ItemRejectionError,
    ItemStatus,
    RunStatus,
    RunSummary,
)
from src.platform.registry import AgentRegistry
from src.platform.storage import PlatformStorage


class PipelineRunner:
    """Config-driven stage orchestrator with retries, isolation, and gate checks."""

    def __init__(
        self,
        config: AppConfig,
        storage: PlatformStorage,
        registry: AgentRegistry,
        llm_client: LLMClient,
        bug_ledger: BugLedger,
        approval_gate: ApprovalGate,
    ) -> None:
        self._config = config
        self._storage = storage
        self._registry = registry
        self._llm_client = llm_client
        self._bug_ledger = bug_ledger
        self._approval_gate = approval_gate

    def run_all(self) -> list[RunSummary]:
        """Run every configured project in YAML order without cross-project crashes."""
        summaries: list[RunSummary] = []
        for project_name in self._config.projects:
            summaries.extend(self.run_project(project_name))
        return summaries

    def run_project(self, project_name: str) -> list[RunSummary]:
        """Run all configured stages of ``project_name`` in declared pipeline order."""
        project = self._get_project(project_name)
        summaries: list[RunSummary] = []
        for stage in project.pipeline:
            summaries.append(self.run_stage(project.name, stage.stage))
        return summaries

    def run_stage(self, project_name: str, stage_name: str) -> RunSummary:
        """Execute a single configured stage for ``project_name``."""
        project = self._get_project(project_name)
        stage_idx, stage_cfg = self._get_stage(project, stage_name)
        next_stage_cfg = (
            project.pipeline[stage_idx + 1]
            if stage_idx + 1 < len(project.pipeline)
            else None
        )

        agent = self._registry.get(stage_cfg.agent)
        run_id = self._storage.create_run(project.name, stage_cfg.stage, agent.name)
        ctx = AgentContext(
            project=project.name,
            stage_name=stage_cfg.stage,
            stage_config=dict(stage_cfg.config),
            output_dir=project.output_dir,
            base_dir=self._config.base_dir,
            llm_client=self._llm_client,
            storage=self._storage,
            approval_gate=self._approval_gate,
        )

        max_retries = self._registry.get_max_retries(
            agent.name,
            self._config.platform.default_max_retries,
        )
        max_attempts = 1 + max(0, max_retries)

        if getattr(agent, "is_source_agent", False):
            return self._execute_source_stage(
                run_id=run_id,
                project=project,
                stage_cfg=stage_cfg,
                next_stage_cfg=next_stage_cfg,
                agent=agent,
                ctx=ctx,
                max_attempts=max_attempts,
            )

        return self._execute_item_stage(
            run_id=run_id,
            project=project,
            stage_cfg=stage_cfg,
            next_stage_cfg=next_stage_cfg,
            agent=agent,
            ctx=ctx,
            max_attempts=max_attempts,
        )

    def _execute_source_stage(
        self,
        *,
        run_id: int,
        project: ProjectConfig,
        stage_cfg: StageConfig,
        next_stage_cfg: StageConfig | None,
        agent: object,
        ctx: AgentContext,
        max_attempts: int,
    ) -> RunSummary:
        items_processed = 0
        items_succeeded = 0
        items_failed = 0
        attempts_used = 1

        next_stage_name, next_status = self._resolve_non_duplicate_transition(
            current_stage_cfg=stage_cfg,
            next_stage_cfg=next_stage_cfg,
            item_key=None,
        )

        for source in project.sources:
            drafts = None
            for attempt in range(1, max_attempts + 1):
                attempts_used = max(attempts_used, attempt)
                try:
                    drafts = agent.ingest_source(source, ctx)  # type: ignore[attr-defined]
                    break
                except Exception as exc:
                    if attempt < max_attempts:
                        continue
                    return self._storage.record_run_crash(
                        run_id=run_id,
                        project=project.name,
                        stage_name=stage_cfg.stage,
                        agent_name=agent.name,  # type: ignore[attr-defined]
                        attempts=attempts_used,
                        items_processed=items_processed,
                        items_succeeded=items_succeeded,
                        items_failed=items_failed + 1,
                        items_duplicated=0,
                        item_key=None,
                        error_code=type(exc).__name__,
                        error_message=str(exc),
                    )

            assert drafts is not None
            for draft in drafts:
                item_key = f"{project.name}:{draft.source_id}:{draft.source_item_id}"
                existing = self._storage.get_item(item_key)
                if existing is not None and not (
                    existing.current_stage == stage_cfg.stage
                    and existing.status == ItemStatus.PENDING
                ):
                    continue

                items_processed += 1
                if draft.rejection is not None:
                    self._storage.upsert_ingested_rejection(
                        run_id=run_id,
                        project=project.name,
                        stage_name=stage_cfg.stage,
                        agent_name=agent.name,  # type: ignore[attr-defined]
                        item_key=item_key,
                        source_id=draft.source_id,
                        source_item_id=draft.source_item_id,
                        payload=draft.payload,
                        error_code=draft.rejection.error_code,
                        error_message=draft.rejection.message,
                    )
                    items_failed += 1
                else:
                    self._storage.upsert_ingested_success(
                        item_key=item_key,
                        project=project.name,
                        source_id=draft.source_id,
                        source_item_id=draft.source_item_id,
                        next_stage=next_stage_name,
                        next_status=next_status,
                        payload=draft.payload,
                    )
                    items_succeeded += 1

        status, error_summary = self._finalize_batch_status(items_succeeded, items_failed)
        return self._storage.finish_run(
            run_id,
            project=project.name,
            status=status,
            attempts=attempts_used,
            items_processed=items_processed,
            items_succeeded=items_succeeded,
            items_failed=items_failed,
            items_duplicated=0,
            error_summary=error_summary,
        )

    def _execute_item_stage(
        self,
        *,
        run_id: int,
        project: ProjectConfig,
        stage_cfg: StageConfig,
        next_stage_cfg: StageConfig | None,
        agent: object,
        ctx: AgentContext,
        max_attempts: int,
    ) -> RunSummary:
        if stage_cfg.human_gate:
            items = self._storage.list_approved_items_for_stage(
                project.name,
                stage_cfg.stage,
            )
        else:
            items = self._storage.list_items_for_stage(
                project.name,
                stage_cfg.stage,
                ItemStatus.PENDING,
            )

        items_processed = 0
        items_succeeded = 0
        items_failed = 0
        items_duplicated = 0
        attempts_used = 1

        for item in items:
            if stage_cfg.human_gate and not self._approval_gate.is_approved(item.item_key):
                return self._storage.record_run_crash(
                    run_id=run_id,
                    project=project.name,
                    stage_name=stage_cfg.stage,
                    agent_name=agent.name,  # type: ignore[attr-defined]
                    attempts=attempts_used,
                    items_processed=items_processed,
                    items_succeeded=items_succeeded,
                    items_failed=items_failed + 1,
                    items_duplicated=items_duplicated,
                    item_key=item.item_key,
                    error_code=ApprovalGateError.__name__,
                    error_message=f"Item '{item.item_key}' lacks approval ledger record.",
                )

            result = None
            rejected = False
            for attempt in range(1, max_attempts + 1):
                attempts_used = max(attempts_used, attempt)
                try:
                    result = agent.process_item(item, ctx)  # type: ignore[attr-defined]
                    break
                except ItemRejectionError as rej:
                    self._storage.commit_item_rejection(
                        run_id=run_id,
                        project=project.name,
                        stage_name=stage_cfg.stage,
                        agent_name=agent.name,  # type: ignore[attr-defined]
                        item_key=item.item_key,
                        error_code=rej.error_code,
                        error_message=rej.message,
                    )
                    items_processed += 1
                    items_failed += 1
                    rejected = True
                    break
                except ApprovalGateError as gate_err:
                    return self._storage.record_run_crash(
                        run_id=run_id,
                        project=project.name,
                        stage_name=stage_cfg.stage,
                        agent_name=agent.name,  # type: ignore[attr-defined]
                        attempts=attempts_used,
                        items_processed=items_processed + 1,
                        items_succeeded=items_succeeded,
                        items_failed=items_failed + 1,
                        items_duplicated=items_duplicated,
                        item_key=item.item_key,
                        error_code=type(gate_err).__name__,
                        error_message=str(gate_err),
                    )
                except Exception as exc:
                    if attempt < max_attempts:
                        continue
                    return self._storage.record_run_crash(
                        run_id=run_id,
                        project=project.name,
                        stage_name=stage_cfg.stage,
                        agent_name=agent.name,  # type: ignore[attr-defined]
                        attempts=attempts_used,
                        items_processed=items_processed + 1,
                        items_succeeded=items_succeeded,
                        items_failed=items_failed + 1,
                        items_duplicated=items_duplicated,
                        item_key=item.item_key,
                        error_code=type(exc).__name__,
                        error_message=str(exc),
                    )

            if rejected or result is None:
                continue

            merged_payload = {**item.payload, **result.payload}
            if result.outcome == "duplicate":
                self._storage.commit_item_success(
                    item_key=item.item_key,
                    next_stage=stage_cfg.stage,
                    next_status=ItemStatus.DUPLICATE,
                    payload=merged_payload,
                    content_hash=result.content_hash,
                    duplicate_of=result.duplicate_of,
                )
                items_processed += 1
                items_succeeded += 1
                items_duplicated += 1
                continue

            try:
                next_stage_name, next_status = self._resolve_non_duplicate_transition(
                    current_stage_cfg=stage_cfg,
                    next_stage_cfg=next_stage_cfg,
                    item_key=item.item_key,
                )
            except ApprovalGateError as gate_err:
                return self._storage.record_run_crash(
                    run_id=run_id,
                    project=project.name,
                    stage_name=stage_cfg.stage,
                    agent_name=agent.name,  # type: ignore[attr-defined]
                    attempts=attempts_used,
                    items_processed=items_processed + 1,
                    items_succeeded=items_succeeded,
                    items_failed=items_failed + 1,
                    items_duplicated=items_duplicated,
                    item_key=item.item_key,
                    error_code=type(gate_err).__name__,
                    error_message=str(gate_err),
                )

            self._storage.commit_item_success(
                item_key=item.item_key,
                next_stage=next_stage_name,
                next_status=next_status,
                payload=merged_payload,
                content_hash=result.content_hash,
                duplicate_of=None,
            )
            items_processed += 1
            items_succeeded += 1

        status, error_summary = self._finalize_batch_status(items_succeeded, items_failed)
        return self._storage.finish_run(
            run_id,
            project=project.name,
            status=status,
            attempts=attempts_used,
            items_processed=items_processed,
            items_succeeded=items_succeeded,
            items_failed=items_failed,
            items_duplicated=items_duplicated,
            error_summary=error_summary,
        )

    def _resolve_non_duplicate_transition(
        self,
        *,
        current_stage_cfg: StageConfig,
        next_stage_cfg: StageConfig | None,
        item_key: str | None,
    ) -> tuple[str, ItemStatus]:
        if next_stage_cfg is not None:
            next_status = (
                ItemStatus.WAITING_APPROVAL
                if next_stage_cfg.human_gate
                else ItemStatus.PENDING
            )
            return next_stage_cfg.stage, next_status

        if current_stage_cfg.human_gate:
            if item_key is None:
                raise ApprovalGateError("Terminal human-gated stage requires an item.")
            self._approval_gate.assert_approved(item_key)
            return "done", ItemStatus.PUBLISHED

        return "done", ItemStatus.PENDING

    @staticmethod
    def _finalize_batch_status(
        items_succeeded: int,
        items_failed: int,
    ) -> tuple[RunStatus, str | None]:
        if items_failed == 0:
            return RunStatus.SUCCESS, None
        return RunStatus.PARTIAL, f"{items_failed} item(s) rejected"

    def _get_project(self, project_name: str) -> ProjectConfig:
        if project_name not in self._config.projects:
            raise KeyError(f"Unknown project '{project_name}'.")
        return self._config.projects[project_name]

    @staticmethod
    def _get_stage(
        project: ProjectConfig,
        stage_name: str,
    ) -> tuple[int, StageConfig]:
        for idx, stage in enumerate(project.pipeline):
            if stage.stage == stage_name:
                return idx, stage
        raise KeyError(
            f"Unknown stage '{stage_name}' in project '{project.name}'."
        )
