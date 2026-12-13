"""Cross-platform launcher for Coding Task Factory (setup, doctor, test, analyze, generate, validate, ui)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _find_python() -> str:
    venv_win = ROOT / ".venv" / "Scripts" / "python.exe"
    venv_posix = ROOT / ".venv" / "bin" / "python"
    if venv_win.is_file():
        return str(venv_win)
    if venv_posix.is_file():
        return str(venv_posix)
    return sys.executable


def _run(cmd: list[str]) -> int:
    return subprocess.run(cmd, cwd=str(ROOT)).returncode


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        print(
            "Usage: python run.py <setup|doctor|test|analyze|generate|validate|ui> [extra args...]\n"
            "Example:\n"
            "  python run.py doctor\n"
            "  python run.py generate --repo-url https://github.com/pallets/click --ref 8.5.1\n"
            "  python run.py ui"
        )
        return 0

    action, rest = args[0].lower(), args[1:]
    py = _find_python()

    if action == "setup":
        venv_dir = ROOT / ".venv"
        if not venv_dir.exists():
            rc = _run([sys.executable, "-m", "venv", str(venv_dir)])
            if rc != 0:
                return rc
            py = _find_python()
        rc = _run([py, "-m", "pip", "install", "--upgrade", "pip"])
        if rc != 0:
            return rc
        return _run([py, "-m", "pip", "install", "-r", "requirements.txt", "-e", ".[dev]"])

    if action == "doctor":
        return _run([py, "-m", "task_factory", "doctor", *rest])
    if action == "test":
        return _run([py, "-m", "pytest", "tests/", "-v", *rest])
    if action == "analyze":
        extra = rest or ["--repo-url", "https://github.com/pallets/click", "--ref", "8.5.1"]
        return _run([py, "-m", "task_factory", "analyze", *extra])
    if action in {"generate", "clean-generate"}:
        extra = list(rest)
        if not any(a in extra for a in ("--repo-url", "--repo")):
            extra = ["--repo-url", "https://github.com/pallets/click", "--ref", "8.5.1", *extra]
        if action == "clean-generate" and "--clean" not in extra:
            extra.append("--clean")
        return _run([py, "-m", "task_factory", "generate", *extra])
    if action == "validate":
        extra = rest or ["--tasks-dir", "generated_tasks"]
        return _run([py, "-m", "task_factory", "validate", *extra])
    if action == "docker":
        extra = rest or ["--tasks-dir", "generated_tasks", "--docker"]
        if "--docker" not in extra:
            extra.append("--docker")
        return _run([py, "-m", "task_factory", "validate", *extra])
    if action == "ui":
        env = os.environ.copy()
        return subprocess.run(
            [py, "-m", "streamlit", "run", "streamlit_app.py", *rest],
            cwd=str(ROOT),
            env=env,
        ).returncode

    print(f"Unknown command: {action}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
