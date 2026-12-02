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


@dataclass(slots=True)
class FactoryConfig:
    """Runtime settings for generating and validating Harbor task packages."""

    repo_path: Path
    output_dir: Path
    base_commit: str | None = None
    repo_slug: str = "pallets/click"
    repo_url: str = "https://github.com/pallets/click"
    repo_license: str = "BSD-3-Clause"
    org_name: str = "innodata"
    num_tasks: int = 5
    max_repair_attempts: int = 3
    max_mutants_per_task: int = 4
    model_chain: list[str] = field(default_factory=lambda: list(DEFAULT_MODEL_CHAIN))
    run_full_regression_during_verify: bool = True
    python_executable: Path | None = None
    docker_base_image: str = "python:3.13-slim"
    pytest_version: str = "9.2.0"
    seed: int = 42
