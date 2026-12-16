from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from src.agents import register_builtin_agents
from src.config_loader import AppConfig, ConfigValidationError, load_config
from src.dashboard.generator import generate_dashboard
from src.platform.app import PlatformApp
from src.platform.approval_gate import ApprovalGate
from src.platform.bug_ledger import BugLedger
from src.platform.models import ApprovalGateError, ApprovalRecord, BugRecord, BugStatus, LLMMode, RunSummary
from src.platform.registry import AgentRegistry
from src.platform.storage import PlatformStorage

DEFAULT_CONFIG_PATH = Path("config/projects.yaml")
DEFAULT_DB_PATH = Path("data/platform.db")
DEFAULT_DASHBOARD_PATH = Path("output/dashboard.html")


def _configure_stdio() -> None:
    """Ensure UTF-8 console output on Windows and POSIX terminals."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _build_shared_flags_parser() -> argparse.ArgumentParser:
    shared = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    shared.add_argument("--config", type=Path, help="Path to projects.yaml configuration file")
    shared.add_argument("--db", type=Path, help="Path to SQLite database file")
    shared.add_argument("--output-dir", type=Path, help="Override base output directory")
    shared.add_argument(
        "--llm",
        choices=[mode.value for mode in LLMMode],
        help="LLM adapter mode (default: offline)",
    )
    return shared


def build_parser() -> argparse.ArgumentParser:
    shared = _build_shared_flags_parser()
    parser = argparse.ArgumentParser(
        prog="python -m src.cli",
        description="Multi-Agent Content Pipeline Platform CLI",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to projects.yaml configuration file (default: config/projects.yaml)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="Path to SQLite database file (default: data/platform.db)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Override base output directory (default: config output_dir & output/dashboard.html)",
    )
    parser.add_argument(
        "--llm",
        choices=[mode.value for mode in LLMMode],
        default=LLMMode.OFFLINE.value,
        help="LLM adapter mode (default: offline)",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("selftest", parents=[shared], help="Run the 6 mandatory platform self-tests")

    run_stage_p = subparsers.add_parser("run-stage", parents=[shared], help="Run a single pipeline stage")
    run_stage_p.add_argument("--project", required=True, help="Project name")
    run_stage_p.add_argument("--stage", required=True, help="Stage name")

    run_project_p = subparsers.add_parser("run-project", parents=[shared], help="Run all stages of a project")
    run_project_p.add_argument("--project", required=True, help="Project name")

    subparsers.add_parser("run-all", parents=[shared], help="Run all projects and regenerate dashboard")
    subparsers.add_parser("dashboard", parents=[shared], help="Generate output/dashboard.html from SQLite")

    bugs_p = subparsers.add_parser("bugs", parents=[shared], help="Inspect and manage the Bug Ledger")
    bugs_sub = bugs_p.add_subparsers(dest="bugs_command", required=True)
    bugs_sub.add_parser("list", parents=[shared], help="List grouped bugs")

    bugs_status_p = bugs_sub.add_parser("set-status", parents=[shared], help="Update bug status")
    bugs_status_p.add_argument("signature", help="Bug signature (<agent>:<error_code>)")
    bugs_status_p.add_argument(
        "status",
        choices=[status.value for status in BugStatus],
        help="New bug status (open | seen | resolved)",
    )

    bugs_requeue_p = bugs_sub.add_parser(
        "requeue",
        parents=[shared],
        help="Requeue rejected items belonging to a bug signature",
    )
    bugs_requeue_p.add_argument("signature", help="Bug signature (<agent>:<error_code>)")

    approve_p = subparsers.add_parser(
        "approve",
        parents=[shared],
        help="Approve waiting items for human-gated publishing",
    )
    approve_p.add_argument("item_key", nargs="?", default=None, help="Exact item_key to approve")
    approve_p.add_argument("--project", default=None, help="Project filter for --all-waiting")
    approve_p.add_argument(
        "--all-waiting",
        action="store_true",
        help="Approve all waiting_approval items (optionally filtered by --project)",
    )

    agents_p = subparsers.add_parser("agents", parents=[shared], help="Inspect registered pipeline agents")
    agents_sub = agents_p.add_subparsers(dest="agents_command", required=True)
    agents_sub.add_parser("list", parents=[shared], help="List registered agents and descriptions")

    approvals_p = subparsers.add_parser("approvals", parents=[shared], help="Inspect human approval audit ledger")
    approvals_sub = approvals_p.add_subparsers(dest="approvals_command", required=True)
    approvals_list_p = approvals_sub.add_parser("list", parents=[shared], help="List recorded approvals")
    approvals_list_p.add_argument("--project", default=None, help="Filter approvals by project")

    return parser


def _dashboard_output_path(output_dir: Path | None) -> Path:
    if output_dir is not None:
        return (output_dir / "dashboard.html").resolve()
    return DEFAULT_DASHBOARD_PATH.resolve()


def _format_run_summary(summary: RunSummary) -> str:
    line = (
        f"[{summary.project}/{summary.stage_name}] agent={summary.agent_name} "
        f"status={summary.status.value} attempts={summary.attempts} "
        f"processed={summary.items_processed} succeeded={summary.items_succeeded} "
        f"duplicated={summary.items_duplicated} failed={summary.items_failed} "
        f"total_items={summary.total_project_items} rejected_items={summary.total_project_rejected}"
    )
    if summary.error_summary:
        line += f" error={summary.error_summary}"
    return line


def _format_bug_line(bug: BugRecord) -> str:
    scope = "چندپروژه‌ای — اشکال ایجنت" if bug.is_multi_project else "تک‌پروژه‌ای — اشکال داده"
    projects = ", ".join(bug.projects_affected) if bug.projects_affected else "-"
    items = ", ".join(bug.affected_items) if bug.affected_items else "-"
    return (
        f"{bug.signature} | agent={bug.agent_name} | status={bug.status.value} | "
        f"count={bug.occurrence_count} | scope={scope} | "
        f"projects=[{projects}] | items=[{items}] | last_seen={bug.last_seen_at}"
    )


def _load_optional_config(config_path: Path) -> AppConfig | None:
    resolved = config_path.resolve()
    if not resolved.exists():
        if config_path != DEFAULT_CONFIG_PATH:
            raise ConfigValidationError(f"Config file not found: {resolved}")
        return None
    return load_config(resolved)


def _handle_selftest() -> int:
    from src.selftest import run_selftest

    results = run_selftest()
    all_passed = True
    for result in results:
        verdict = "قبول" if result.passed else "رد"
        detail = f" — {result.detail}" if result.detail else ""
        print(f"{result.label}: {verdict}{detail}")
        if not result.passed:
            all_passed = False
    return 0 if all_passed else 1


def _handle_run_stage(args: argparse.Namespace) -> int:
    app = PlatformApp.from_paths(
        config_path=args.config,
        db_path=args.db,
        output_dir=args.output_dir,
        llm_mode=LLMMode(args.llm),
    )
    summary = app.runner.run_stage(args.project, args.stage)
    print(_format_run_summary(summary))
    return 0


def _handle_run_project(args: argparse.Namespace) -> int:
    app = PlatformApp.from_paths(
        config_path=args.config,
        db_path=args.db,
        output_dir=args.output_dir,
        llm_mode=LLMMode(args.llm),
    )
    summaries = app.runner.run_project(args.project)
    for summary in summaries:
        print(_format_run_summary(summary))
    if summaries:
        last = summaries[-1]
        print(
            f"Project '{args.project}' summary: total_items={last.total_project_items} "
            f"rejected_items={last.total_project_rejected}"
        )
    return 0


def _handle_run_all(args: argparse.Namespace) -> int:
    app = PlatformApp.from_paths(
        config_path=args.config,
        db_path=args.db,
        output_dir=args.output_dir,
        llm_mode=LLMMode(args.llm),
    )
    summaries = app.runner.run_all()
    for summary in summaries:
        print(_format_run_summary(summary))
    dash_path = generate_dashboard(
        db_path=Path(args.db).resolve(),
        output_path=_dashboard_output_path(args.output_dir),
        config=app.config,
        registry=app.registry,
        storage=app.storage,
    )
    print(f"Dashboard generated: {dash_path}")
    return 0


def _handle_dashboard(args: argparse.Namespace) -> int:
    db_path = Path(args.db).resolve()
    config = _load_optional_config(args.config)
    registry = register_builtin_agents(AgentRegistry())
    storage = PlatformStorage(db_path) if db_path.exists() else None
    dash_path = generate_dashboard(
        db_path=db_path,
        output_path=_dashboard_output_path(args.output_dir),
        config=config,
        registry=registry,
        storage=storage,
    )
    print(f"Dashboard generated: {dash_path}")
    return 0


def _handle_bugs(args: argparse.Namespace) -> int:
    storage = PlatformStorage(Path(args.db).resolve())
    ledger = BugLedger(storage)
    if args.bugs_command == "list":
        bugs = ledger.list_bugs()
        if not bugs:
            print("No bugs recorded.")
            return 0
        for bug in bugs:
            print(_format_bug_line(bug))
        return 0
    if args.bugs_command == "set-status":
        updated = ledger.set_status(args.signature, BugStatus(args.status))
        print(_format_bug_line(updated))
        return 0
    if args.bugs_command == "requeue":
        requeued = ledger.requeue_bug(args.signature)
        print(f"Requeued {len(requeued)} item(s) for bug '{args.signature}': {', '.join(requeued) if requeued else 'none'}")
        return 0
    raise ValueError(f"Unsupported bugs subcommand: {args.bugs_command}")


def _format_approval_line(record: ApprovalRecord) -> str:
    return (
        f"{record.item_key} | project={record.project} | stage={record.current_stage} | "
        f"status={record.item_status.value} | approved_by={record.approved_by} | "
        f"approved_at={record.approved_at}"
    )


def _handle_agents(args: argparse.Namespace) -> int:
    if args.agents_command != "list":
        raise ValueError(f"Unsupported agents subcommand: {args.agents_command}")
    registry = register_builtin_agents(AgentRegistry())
    for name in registry.list_names():
        agent = registry.get(name)
        kind = "source" if getattr(agent, "is_source_agent", False) else "item"
        raw_retries = getattr(agent, "max_retries", None)
        retries_str = str(raw_retries) if isinstance(raw_retries, int) else "default"
        desc = getattr(agent, "description", "") or "-"
        print(f"{name} | type={kind} | max_retries={retries_str} | description={desc}")
    return 0


def _handle_approvals(args: argparse.Namespace) -> int:
    if args.approvals_command != "list":
        raise ValueError(f"Unsupported approvals subcommand: {args.approvals_command}")
    storage = PlatformStorage(Path(args.db).resolve())
    gate = ApprovalGate(storage)
    records = gate.list_approvals(project=args.project)
    if not records:
        print("No approvals recorded.")
        return 0
    for rec in records:
        print(_format_approval_line(rec))
    return 0


def _handle_approve(args: argparse.Namespace) -> int:
    storage = PlatformStorage(Path(args.db).resolve())
    gate = ApprovalGate(storage)
    if args.all_waiting:
        if args.item_key is not None:
            raise ValueError("Cannot specify both <item_key> and --all-waiting.")
        approved_keys = gate.approve_all_waiting(project=args.project)
        print(
            f"Approved {len(approved_keys)} waiting item(s): "
            f"{', '.join(approved_keys) if approved_keys else 'none'}"
        )
        if approved_keys:
            projects = (
                [args.project]
                if args.project
                else sorted({key.split(":", 1)[0] for key in approved_keys if ":" in key})
            )
            for proj in projects:
                print(
                    f"Next step: run 'python -m src.cli run-stage --project {proj} --stage publish' "
                    "to write the .txt file(s)."
                )
        return 0
    if args.item_key is None:
        raise ValueError("Provide <item_key> or pass --all-waiting.")
    record = gate.approve_item(args.item_key)
    print(f"Approved item '{record.item_key}' for stage '{record.current_stage}'.")
    print(
        f"Next step: run 'python -m src.cli run-stage --project {record.project} --stage {record.current_stage}' "
        "to write the .txt file(s)."
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        if args.command == "selftest":
            return _handle_selftest()
        if args.command == "run-stage":
            return _handle_run_stage(args)
        if args.command == "run-project":
            return _handle_run_project(args)
        if args.command == "run-all":
            return _handle_run_all(args)
        if args.command == "dashboard":
            return _handle_dashboard(args)
        if args.command == "bugs":
            return _handle_bugs(args)
        if args.command == "approve":
            return _handle_approve(args)
        if args.command == "agents":
            return _handle_agents(args)
        if args.command == "approvals":
            return _handle_approvals(args)
        parser.error(f"Unknown command: {args.command}")
        return 2
    except (ConfigValidationError, ApprovalGateError, KeyError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
