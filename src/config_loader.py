from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from src.platform.registry import AgentRegistry

__all__ = [
    "ConfigValidationError",
    "PlatformSettings",
    "SourceConfig",
    "StageConfig",
    "ProjectConfig",
    "AppConfig",
    "load_config",
]


class ConfigValidationError(ValueError):
    """Raised when projects.yaml fails structural or semantic validation."""


@dataclass(frozen=True)
class PlatformSettings:
    stuck_item_minutes: int = 60
    stale_run_minutes: int = 30
    default_max_retries: int = 2


@dataclass(frozen=True)
class SourceConfig:
    id: str
    path: Path


@dataclass(frozen=True)
class StageConfig:
    stage: str
    agent: str
    config: dict[str, Any] = field(default_factory=dict)
    human_gate: bool = False


@dataclass(frozen=True)
class ProjectConfig:
    name: str
    display_name: str
    output_dir: Path
    sources: list[SourceConfig]
    pipeline: list[StageConfig]


@dataclass(frozen=True)
class AppConfig:
    platform: PlatformSettings
    projects: dict[str, ProjectConfig]
    base_dir: Path


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate mapping keys."""


def _construct_mapping_no_duplicates(
    loader: yaml.SafeLoader,
    node: yaml.MappingNode,
    deep: bool = False,
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            exists = key in mapping
        except TypeError as exc:
            raise ConfigValidationError(f"Unhashable YAML key: {key!r}") from exc
        if exists:
            raise ConfigValidationError(f"Duplicate YAML key detected: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping_no_duplicates,
)


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigValidationError(f"{field_name} must be a non-empty string")
    return value.strip()


def _require_int(value: Any, field_name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigValidationError(f"{field_name} must be an integer")
    if value < minimum:
        raise ConfigValidationError(f"{field_name} must be >= {minimum}, got {value}")
    return value


def _resolve_path(raw_path: str, base_dir: Path, field_name: str) -> Path:
    text = _require_non_empty_str(raw_path, field_name)
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = base_dir / candidate
    return candidate.resolve()


def _agent_exists(registry: AgentRegistry, agent_name: str) -> bool:
    if hasattr(registry, "has"):
        return bool(registry.has(agent_name))
    return agent_name in registry


def _parse_platform(raw_platform: Any) -> PlatformSettings:
    if raw_platform is None:
        return PlatformSettings()
    if not isinstance(raw_platform, dict):
        raise ConfigValidationError("'platform' section must be a mapping")
    stuck = _require_int(
        raw_platform.get("stuck_item_minutes", 60),
        "platform.stuck_item_minutes",
        minimum=1,
    )
    stale = _require_int(
        raw_platform.get("stale_run_minutes", 30),
        "platform.stale_run_minutes",
        minimum=1,
    )
    retries = _require_int(
        raw_platform.get("default_max_retries", 2),
        "platform.default_max_retries",
        minimum=0,
    )
    return PlatformSettings(
        stuck_item_minutes=stuck,
        stale_run_minutes=stale,
        default_max_retries=retries,
    )


def _parse_sources(
    raw_sources: Any,
    project_name: str,
    base_dir: Path,
) -> list[SourceConfig]:
    if not isinstance(raw_sources, list) or not raw_sources:
        raise ConfigValidationError(
            f"Project {project_name!r} must define a non-empty 'sources' list"
        )
    sources: list[SourceConfig] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(raw_sources):
        if not isinstance(entry, dict):
            raise ConfigValidationError(
                f"Project {project_name!r} sources[{idx}] must be a mapping"
            )
        source_id = _require_non_empty_str(
            entry.get("id"), f"projects.{project_name}.sources[{idx}].id"
        )
        if source_id in seen_ids:
            raise ConfigValidationError(
                f"Project {project_name!r} has duplicate source id: {source_id!r}"
            )
        seen_ids.add(source_id)
        source_path = _resolve_path(
            entry.get("path"),
            base_dir,
            f"projects.{project_name}.sources[{idx}].path",
        )
        sources.append(SourceConfig(id=source_id, path=source_path))
    return sources


def _parse_pipeline(
    raw_pipeline: Any,
    project_name: str,
    registry: AgentRegistry | None,
) -> list[StageConfig]:
    if not isinstance(raw_pipeline, list) or not raw_pipeline:
        raise ConfigValidationError(
            f"Project {project_name!r} must define a non-empty 'pipeline' list"
        )
    stages: list[StageConfig] = []
    seen_stages: set[str] = set()
    for idx, entry in enumerate(raw_pipeline):
        if not isinstance(entry, dict):
            raise ConfigValidationError(
                f"Project {project_name!r} pipeline[{idx}] must be a mapping"
            )
        stage_name = _require_non_empty_str(
            entry.get("stage"), f"projects.{project_name}.pipeline[{idx}].stage"
        )
        if stage_name in seen_stages:
            raise ConfigValidationError(
                f"Project {project_name!r} has duplicate stage name: {stage_name!r}"
            )
        seen_stages.add(stage_name)

        agent_name = _require_non_empty_str(
            entry.get("agent"), f"projects.{project_name}.pipeline[{idx}].agent"
        )
        if registry is not None and not _agent_exists(registry, agent_name):
            raise ConfigValidationError(
                f"Project {project_name!r} stage {stage_name!r} references unknown agent: {agent_name!r}"
            )

        raw_stage_cfg = entry.get("config")
        if raw_stage_cfg is None:
            stage_cfg: dict[str, Any] = {}
        elif isinstance(raw_stage_cfg, dict):
            stage_cfg = dict(raw_stage_cfg)
        else:
            raise ConfigValidationError(
                f"projects.{project_name}.pipeline[{idx}].config must be a mapping"
            )

        raw_gate = entry.get("human_gate", False)
        if not isinstance(raw_gate, bool):
            raise ConfigValidationError(
                f"projects.{project_name}.pipeline[{idx}].human_gate must be a boolean"
            )

        stages.append(
            StageConfig(
                stage=stage_name,
                agent=agent_name,
                config=stage_cfg,
                human_gate=raw_gate,
            )
        )
    return stages


def _parse_project(
    raw_name: Any,
    raw_body: Any,
    base_dir: Path,
    registry: AgentRegistry | None,
) -> ProjectConfig:
    project_name = _require_non_empty_str(raw_name, "project name")
    if not isinstance(raw_body, dict):
        raise ConfigValidationError(
            f"Project {project_name!r} configuration must be a mapping"
        )
    display_name_raw = raw_body.get("display_name", project_name)
    display_name = _require_non_empty_str(
        display_name_raw, f"projects.{project_name}.display_name"
    )
    output_dir = _resolve_path(
        raw_body.get("output_dir"),
        base_dir,
        f"projects.{project_name}.output_dir",
    )
    if output_dir.exists() and not output_dir.is_dir():
        raise ConfigValidationError(
            f"projects.{project_name}.output_dir points to an existing non-directory: {output_dir}"
        )
    sources = _parse_sources(raw_body.get("sources"), project_name, base_dir)
    pipeline = _parse_pipeline(raw_body.get("pipeline"), project_name, registry)
    return ProjectConfig(
        name=project_name,
        display_name=display_name,
        output_dir=output_dir,
        sources=sources,
        pipeline=pipeline,
    )


def load_config(
    config_path: Path,
    registry: AgentRegistry | None = None,
    base_dir: Path | None = None,
) -> AppConfig:
    """Load and strictly validate projects.yaml into an AppConfig."""
    resolved_config = Path(config_path).resolve()
    if not resolved_config.is_file():
        raise ConfigValidationError(f"Config file not found: {resolved_config}")

    if base_dir is not None:
        resolved_base = Path(base_dir).resolve()
    elif resolved_config.parent.name == "config":
        resolved_base = resolved_config.parent.parent
    else:
        resolved_base = resolved_config.parent

    try:
        raw_text = resolved_config.read_text(encoding="utf-8")
        data = yaml.load(raw_text, Loader=_UniqueKeySafeLoader)
    except ConfigValidationError:
        raise
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
        raise ConfigValidationError(
            f"Failed to parse YAML config {resolved_config}: {exc}"
        ) from exc

    if not isinstance(data, dict):
        raise ConfigValidationError("Top-level configuration must be a YAML mapping")

    platform = _parse_platform(data.get("platform"))

    raw_projects = data.get("projects")
    if not isinstance(raw_projects, dict) or not raw_projects:
        raise ConfigValidationError("Configuration must define a non-empty 'projects' mapping")

    projects: dict[str, ProjectConfig] = {}
    for raw_name, raw_body in raw_projects.items():
        project = _parse_project(raw_name, raw_body, resolved_base, registry)
        if project.name in projects:
            raise ConfigValidationError(f"Duplicate project name: {project.name!r}")
        projects[project.name] = project

    return AppConfig(platform=platform, projects=projects, base_dir=resolved_base)
