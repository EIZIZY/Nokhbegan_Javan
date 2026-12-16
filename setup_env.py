from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def _configure_utf8_stdio() -> None:
    """Ensure UTF-8 output on Windows consoles without crashing on older streams."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _parse_min_python_version(version_file: Path) -> tuple[int, int]:
    """Read minimum major.minor Python version from .python-version."""
    if not version_file.is_file():
        return (3, 11)
    raw = version_file.read_text(encoding="utf-8").strip()
    parts = raw.split(".")
    if len(parts) < 2:
        raise ValueError(f"Invalid .python-version format: {raw!r}")
    return (int(parts[0]), int(parts[1]))


def _get_venv_python(venv_dir: Path) -> Path:
    """Return the platform-appropriate Python executable path inside .venv."""
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _run(cmd: list[str], cwd: Path) -> None:
    """Run a subprocess and raise on non-zero exit."""
    result = subprocess.run(cmd, cwd=str(cwd), check=False)
    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed with exit code {result.returncode}: {' '.join(cmd)}"
        )


def _check_required_sources(root_dir: Path, venv_python: Path) -> None:
    """Verify staged source files exist (and all sources declared in config/projects.yaml)."""
    required_files = [
        root_dir / "data" / "sources" / "telegram" / "منبع-۱-کانال-مرجع.json",
        root_dir / "data" / "sources" / "telegram" / "منبع-۲-کانال-مرجع.json",
    ]
    missing = [p for p in required_files if not p.is_file()]
    if missing:
        missing_str = ", ".join(str(p.relative_to(root_dir)) for p in missing)
        raise FileNotFoundError(f"Missing required source file(s): {missing_str}")

    config_file = root_dir / "config" / "projects.yaml"
    if config_file.is_file():
        check_script = (
            "import sys, yaml; "
            "from pathlib import Path; "
            "root = Path(sys.argv[1]); "
            "data = yaml.safe_load((root / 'config' / 'projects.yaml').read_text(encoding='utf-8')); "
            "missing = [src['path'] for p in (data.get('projects') or {}).values() "
            "for src in (p.get('sources') or []) if not (root / src['path']).is_file()]; "
            "sys.exit(0 if not missing else f'Missing configured source(s): {missing}')"
        )
        _run([str(venv_python), "-c", check_script, str(root_dir)], cwd=root_dir)


def main() -> int:
    _configure_utf8_stdio()
    root_dir = Path(__file__).resolve().parent
    version_file = root_dir / ".python-version"
    requirements_file = root_dir / "requirements.txt"
    venv_dir = root_dir / ".venv"

    try:
        min_version = _parse_min_python_version(version_file)
    except ValueError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    current = (sys.version_info.major, sys.version_info.minor)
    if current < min_version:
        print(
            f"[ERROR] Python {min_version[0]}.{min_version[1]}+ is required, "
            f"but running Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}.",
            file=sys.stderr,
        )
        return 1

    print(
        f"[OK] Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro} "
        f"(>= {min_version[0]}.{min_version[1]})"
    )

    if not requirements_file.is_file():
        print(f"[ERROR] Missing {requirements_file}", file=sys.stderr)
        return 1

    venv_python = _get_venv_python(venv_dir)
    if not venv_python.is_file():
        print(f"[INFO] Creating virtual environment at {venv_dir} ...")
        try:
            _run([sys.executable, "-m", "venv", str(venv_dir)], cwd=root_dir)
        except RuntimeError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
    else:
        print(f"[OK] Virtual environment already exists at {venv_dir}")

    if not venv_python.is_file():
        print(f"[ERROR] Expected venv interpreter not found: {venv_python}", file=sys.stderr)
        return 1

    print(f"[INFO] Installing dependencies from {requirements_file.name} ...")
    try:
        _run(
            [str(venv_python), "-m", "pip", "install", "-r", str(requirements_file)],
            cwd=root_dir,
        )
    except RuntimeError as exc:
        print(f"[ERROR] Failed to install dependencies: {exc}", file=sys.stderr)
        return 1

    print("[INFO] Running smoke import check (yaml, jinja2, sqlite3) ...")
    try:
        _run(
            [
                str(venv_python),
                "-c",
                "import yaml, jinja2, sqlite3; print('Imports OK:', yaml.__name__, jinja2.__name__, sqlite3.__name__)",
            ],
            cwd=root_dir,
        )
    except RuntimeError as exc:
        print(f"[ERROR] Smoke import check failed: {exc}", file=sys.stderr)
        return 1

    print("[INFO] Verifying required source files ...")
    try:
        _check_required_sources(root_dir, venv_python)
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    print("[OK] Required source files verified.")

    py_cmd = r".venv\Scripts\python" if os.name == "nt" else ".venv/bin/python"
    print("\nSetup complete. Next commands:")
    print(f"  {py_cmd} -m src.cli selftest")
    print(f"  {py_cmd} -m src.cli run-all")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
