"""Cross-platform environment diagnostics (`python -m task_factory doctor`)."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table


@dataclass(slots=True)
class DoctorCheck:
    """Result of a single environment prerequisite check."""

    name: str
    status: str  # "PASS" | "WARN" | "FAIL"
    detail: str
    fix: str = ""


def run_doctor_checks(project_root: Path | None = None) -> list[DoctorCheck]:
    """Run Python, API key, git, Docker, network, and disk space checks."""
    root = (project_root or Path.cwd()).resolve()
    load_dotenv(root / ".env")
    checks: list[DoctorCheck] = []

    # 1. Python version >= 3.11
    ver = sys.version_info
    py_ok = (ver.major, ver.minor) >= (3, 11)
    checks.append(
        DoctorCheck(
            name="Python >= 3.11",
            status="PASS" if py_ok else "FAIL",
            detail=f"{ver.major}.{ver.minor}.{ver.micro} ({sys.executable})",
            fix="" if py_ok else "Install Python 3.11+ and recreate .venv: python -m venv .venv",
        )
    )

    # 2. GEMINI_API_KEY
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    checks.append(
        DoctorCheck(
            name="GEMINI_API_KEY",
            status="PASS" if api_key else "WARN",
            detail="Configured (non-empty)" if api_key else "Not set (UI sample mode still works)",
            fix="" if api_key else "Set GEMINI_API_KEY in .env or export GEMINI_API_KEY=<your-key>",
        )
    )

    # 3. Git executable
    git_bin = shutil.which("git")
    if git_bin:
        proc = subprocess.run([git_bin, "--version"], capture_output=True, text=True)
        git_ver = proc.stdout.strip() or "git found"
        checks.append(DoctorCheck(name="Git CLI", status="PASS", detail=git_ver))
    else:
        checks.append(
            DoctorCheck(
                name="Git CLI",
                status="FAIL",
                detail="git executable not found on PATH",
                fix="Install Git (https://git-scm.com/downloads) and ensure `git` is on PATH.",
            )
        )

    # 4. Docker CLI + daemon
    docker_bin = shutil.which("docker")
    if not docker_bin and sys.platform == "win32":
        win_docker = Path(r"C:\Program Files\Docker\Docker\resources\bin\docker.exe")
        if win_docker.is_file():
            docker_bin = str(win_docker)
    if docker_bin:
        proc = subprocess.run([docker_bin, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=8)
        if proc.returncode == 0:
            checks.append(
                DoctorCheck(
                    name="Docker Daemon",
                    status="PASS",
                    detail=f"Running (server v{proc.stdout.strip()})",
                )
            )
        else:
            checks.append(
                DoctorCheck(
                    name="Docker Daemon",
                    status="WARN",
                    detail="Docker CLI installed, daemon not running",
                    fix="Start Docker Desktop (or `sudo systemctl start docker` on Linux) for container validation.",
                )
            )
    else:
        checks.append(
            DoctorCheck(
                name="Docker Daemon",
                status="WARN",
                detail="docker executable not found (optional for local pytest validation)",
                fix="Install Docker Desktop / Docker Engine and verify `docker info` succeeds.",
            )
        )

    # 5. Network reachability (GitHub + Gemini endpoint)
    net_ok = False
    try:
        with socket.create_connection(("github.com", 443), timeout=3):
            net_ok = True
    except OSError:
        net_ok = False
    checks.append(
        DoctorCheck(
            name="Network (GitHub HTTPS)",
            status="PASS" if net_ok else "WARN",
            detail="Reachable (github.com:443)" if net_ok else "Could not reach github.com:443",
            fix="" if net_ok else "Check internet/proxy access to clone GitHub repositories and call Gemini API.",
        )
    )

    # 6. Disk space >= 2 GB free
    usage = shutil.disk_usage(root)
    free_gb = usage.free / (1024**3)
    disk_ok = free_gb >= 2.0
    checks.append(
        DoctorCheck(
            name="Disk Space",
            status="PASS" if disk_ok else "WARN",
            detail=f"{free_gb:.1f} GB free at {root}",
            fix="" if disk_ok else "Free at least 2 GB of disk space for clones, temp checkouts, and Docker images.",
        )
    )

    return checks


def print_doctor_report(checks: list[DoctorCheck], console: Console | None = None) -> int:
    """Render a diagnostic table and return exit code (1 if any FAIL)."""
    out = console or Console()
    table = Table(title="Coding Task Factory Doctor")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Details")
    table.add_column("How to Fix")

    has_fail = False
    for chk in checks:
        color = "green" if chk.status == "PASS" else ("yellow" if chk.status == "WARN" else "red")
        if chk.status == "FAIL":
            has_fail = True
        table.add_row(chk.name, f"[{color}]{chk.status}[/{color}]", chk.detail, chk.fix or "-")

    out.print(table)
    return 1 if has_fail else 0
