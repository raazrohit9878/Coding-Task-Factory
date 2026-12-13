"""Configuration models and defaults for the Coding Task Factory pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MODEL_CHAIN: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
    "gemini-3.5-flash",
)

DEFAULT_SOLVER_MODEL_CHAIN: tuple[str, ...] = (
    "gemini-3.7-flash",
    "gemini-3.5-flash",
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
)

DEFAULT_JUDGE_MODEL_CHAIN: tuple[str, ...] = (
    "gemini-3.5-flash",
    "gemini-3.8-flash",
    "gemini-3.7-flash",
)

DEFAULT_PYTHON_VERSION = "3.12"
DEFAULT_MAX_REPO_MB = 500
DEFAULT_MAX_BASELINE_RUNTIME_SEC = 300


@dataclass(slots=True)
class FactoryConfig:
    """Runtime settings for generating and validating Harbor task packages."""

    repo_path: Path
    output_dir: Path
    base_commit: str | None = None
    repo_slug: str = ""
    repo_url: str = ""
    repo_license: str = "UNKNOWN"
    org_name: str = "task-factory"
    num_tasks: int = 5
    max_repair_attempts: int = 3
    max_mutants_per_task: int = 4
    model_chain: list[str] = field(default_factory=lambda: list(DEFAULT_MODEL_CHAIN))
    solver_model_chain: list[str] = field(default_factory=lambda: list(DEFAULT_SOLVER_MODEL_CHAIN))
    judge_model_chain: list[str] = field(default_factory=lambda: list(DEFAULT_JUDGE_MODEL_CHAIN))
    solver_attempts: int = 3
    enable_blind_solver: bool = True
    enable_spec_judge: bool = True
    pinned_model: str | None = None
    allow_fallback: bool = True
    run_full_regression_during_verify: bool = True
    python_executable: Path | None = None
    language: str = "python"
    python_version: str = DEFAULT_PYTHON_VERSION
    docker_base_image: str = f"python:{DEFAULT_PYTHON_VERSION}-slim"
    install_command: str = "pip install --no-cache-dir -e ."
    test_runner: str = "pytest"
    test_paths: list[str] = field(default_factory=lambda: ["tests"])
    pytest_version: str = "9.2.0"
    allow_baseline_failures: bool = False
    max_repo_mb: int = DEFAULT_MAX_REPO_MB
    max_baseline_runtime_sec: int = DEFAULT_MAX_BASELINE_RUNTIME_SEC
    workdir: Path = field(default_factory=lambda: Path("workdir"))
    seed: int = 42

    @property
    def repo_name(self) -> str:
        """Short repository name derived from repo_slug or directory name."""
        if self.repo_slug and "/" in self.repo_slug:
            return self.repo_slug.rsplit("/", 1)[-1]
        return self.repo_path.name
