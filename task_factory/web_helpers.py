"""Shared helpers for the Coding Task Factory Streamlit prototype."""

from __future__ import annotations

import difflib
import json
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from task_factory.config import DEFAULT_MODEL_CHAIN
from task_factory.llm import GeminiClient
from task_factory.planner import PlannedTask, plan_feature_tasks
from task_factory.repo_analyzer import RepoAnalysis, analyze_repository
from task_factory.synthesizer import SynthesizedTask, synthesize_task

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GENERATED_TASKS_DIR = PROJECT_ROOT / "generated_tasks"
LOCAL_REPO_DIR = PROJECT_ROOT / "repos" / "click"
CLICK_REPO_URL = "https://github.com/pallets/click.git"
CLICK_TAG = "8.5.1"


def _find_task_dir(task_id: str) -> Path | None:
    if not GENERATED_TASKS_DIR.is_dir():
        return None
    direct = GENERATED_TASKS_DIR / task_id
    if (direct / "task.toml").is_file():
        return direct
    for sub in sorted(GENERATED_TASKS_DIR.iterdir()):
        if sub.is_dir():
            cand = sub / task_id
            if (cand / "task.toml").is_file():
                return cand
    return None


def load_validation_report() -> dict[str, Any]:
    """Load the generated validation_report.json payload (supporting nested repo folders)."""
    candidates = [GENERATED_TASKS_DIR / "validation_report.json"]
    if GENERATED_TASKS_DIR.is_dir():
        candidates.extend(sorted(GENERATED_TASKS_DIR.glob("*/validation_report.json")))
    for report_path in candidates:
        if report_path.is_file():
            return json.loads(report_path.read_text(encoding="utf-8"))
    return {"tasks": []}


def load_validation_markdown() -> str:
    """Read VALIDATION_REPORT.md if present (supporting nested repo folders)."""
    candidates = [GENERATED_TASKS_DIR / "VALIDATION_REPORT.md"]
    if GENERATED_TASKS_DIR.is_dir():
        candidates.extend(sorted(GENERATED_TASKS_DIR.glob("*/VALIDATION_REPORT.md")))
    for md_path in candidates:
        if md_path.is_file():
            return md_path.read_text(encoding="utf-8")
    return ""


def list_generated_task_ids() -> list[str]:
    """Return sorted Harbor task directory names under generated_tasks/."""
    if not GENERATED_TASKS_DIR.is_dir():
        return []
    found: list[str] = []
    for p in sorted(GENERATED_TASKS_DIR.iterdir()):
        if not p.is_dir():
            continue
        if (p / "task.toml").is_file():
            found.append(p.name)
        else:
            for child in sorted(p.iterdir()):
                if child.is_dir() and (child / "task.toml").is_file():
                    found.append(child.name)
    return found


def load_task_package(task_id: str) -> dict[str, Any]:
    """Read inspectable files for a single generated Harbor task package."""
    task_dir = _find_task_dir(task_id)
    if task_dir is None or not task_dir.is_dir():
        raise FileNotFoundError(f"Task package not found: {task_id}")

    task_toml_text = _read_text(task_dir / "task.toml")
    task_toml = tomllib.loads(task_toml_text) if task_toml_text else {}
    feature_files = sorted((task_dir / "tests").glob("test_feature_*.py"))
    feature_test_name = feature_files[0].name if feature_files else "test_feature.py"

    fail_to_pass = _read_json_list(task_dir / "tests" / "fail_to_pass.json")
    pass_to_pass = _read_json_list(task_dir / "tests" / "pass_to_pass.json")

    return {
        "task_id": task_id,
        "task_toml_raw": task_toml_text,
        "task_toml": task_toml,
        "instruction_md": _read_text(task_dir / "instruction.md"),
        "solution_patch": _read_text(task_dir / "solution" / "solution.patch"),
        "solve_sh": _read_text(task_dir / "solution" / "solve.sh"),
        "dockerfile": _read_text(task_dir / "environment" / "Dockerfile"),
        "feature_test_name": feature_test_name,
        "feature_test_code": _read_text(feature_files[0]) if feature_files else "",
        "fail_to_pass": fail_to_pass,
        "pass_to_pass": pass_to_pass,
        "run_eval_py": _read_text(task_dir / "tests" / "run_eval.py"),
        "test_sh": _read_text(task_dir / "tests" / "test.sh"),
    }


def ensure_click_repo() -> Path:
    """Return local repos/click checkout, or clone tag 8.5.1 into temp dir on Cloud."""
    if (LOCAL_REPO_DIR / ".git").exists():
        return LOCAL_REPO_DIR

    cloud_cache = Path(tempfile.gettempdir()) / "innodata_click_851"
    if not (cloud_cache / ".git").exists():
        cloud_cache.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", CLICK_TAG, CLICK_REPO_URL, str(cloud_cache)],
            check=True,
            capture_output=True,
            text=True,
        )
    return cloud_cache


def run_live_repo_analysis() -> RepoAnalysis:
    """Run RepoAnalyzer against pallets/click @ 8.5.1 with src/ on PYTHONPATH."""
    repo_path = ensure_click_repo()
    src_dir = repo_path / "src"
    prev_py = os.environ.get("PYTHONPATH")
    if src_dir.is_dir():
        os.environ["PYTHONPATH"] = (
            f"{src_dir}{os.pathsep}{prev_py}" if prev_py else str(src_dir)
        )
    try:
        return analyze_repository(
            repo_path,
            repo_slug="pallets/click",
            repo_url="https://github.com/pallets/click",
            python_exe=Path(sys.executable),
        )
    finally:
        if prev_py is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = prev_py


def resolve_gemini_api_key(explicit_key: str, secrets_obj: Any | None = None) -> str:
    """Resolve Gemini API key from explicit input, Streamlit secrets, or .env."""
    if explicit_key and explicit_key.strip():
        return explicit_key.strip()
    if secrets_obj is not None:
        try:
            secret_val = secrets_obj.get("GEMINI_API_KEY", "")
            if secret_val:
                return str(secret_val).strip()
        except Exception:
            pass
    load_dotenv(PROJECT_ROOT / ".env")
    return os.getenv("GEMINI_API_KEY", "").strip()


def run_live_plan_and_synthesize(
    analysis: RepoAnalysis,
    *,
    api_key: str,
    subsystem_hint: str,
    model_name: str,
) -> tuple[PlannedTask, SynthesizedTask, str, str, str]:
    """Plan 1 new feature task and synthesize its spec, FileEdits, diff, and pytest suite."""
    models = [model_name] + [m for m in DEFAULT_MODEL_CHAIN if m != model_name]
    client = GeminiClient(models, api_key=api_key)
    existing_slugs = {t.removeprefix("click__") for t in list_generated_task_ids()}
    known_subsystems = {"types", "formatting", "testing", "parser", "core_commands"}
    chosen = subsystem_hint.strip().lower()
    excluded_subsystems = (
        known_subsystems - {chosen} if chosen and chosen != "auto" else set()
    )
    planned_list, plan_model = plan_feature_tasks(
        client,
        analysis,
        num_tasks=1,
        exclude_slugs=existing_slugs,
        exclude_subsystems=excluded_subsystems,
    )
    planned = planned_list[0]
    synthesized, synth_model = synthesize_task(client, analysis.repo_path, planned)
    diff_text = build_edits_diff(analysis.repo_path, synthesized)
    return planned, synthesized, plan_model, synth_model, diff_text


def build_edits_diff(repo_path: Path, synthesized: SynthesizedTask) -> str:
    """Render a unified diff preview for FileEdit hunks against repo_path."""
    chunks: list[str] = []
    for edit in synthesized.edits:
        target = repo_path / edit.path
        if not target.is_file():
            chunks.append(f"# Target not found: {edit.path}")
            continue
        before = target.read_text(encoding="utf-8")
        if edit.search not in before:
            chunks.append(f"# Search block did not match verbatim in {edit.path}")
            continue
        after = before.replace(edit.search, edit.replace, 1)
        diff_lines = difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{edit.path}",
            tofile=f"b/{edit.path}",
        )
        chunks.append("".join(diff_lines))
    return "\n".join(chunks).strip()


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _read_json_list(path: Path) -> list[str]:
    if not path.is_file():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")))
