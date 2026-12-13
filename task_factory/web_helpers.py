"""Shared helpers for the Coding Task Factory Streamlit wizard and solution runner."""

from __future__ import annotations

import difflib
import io
import json
import os
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from task_factory.config import (
    DEFAULT_JUDGE_MODEL_CHAIN,
    DEFAULT_MODEL_CHAIN,
    DEFAULT_SOLVER_MODEL_CHAIN,
    FactoryConfig,
)
from task_factory.llm import GeminiClient
from task_factory.packager import package_harbor_task
from task_factory.planner import PlannedTask, plan_feature_tasks
from task_factory.repo_analyzer import (
    EnvironmentSpec,
    RepoAnalysis,
    analyze_repository,
    prepare_repo,
    validate_github_https_url,
)
from task_factory.synthesizer import SynthesizedTask, synthesize_task
from task_factory.verifier import (
    PytestSummary,
    VerifiedTask,
    _create_isolated_checkout,
    _run_cmd,
    compute_reward,
    run_baseline_gate,
    run_feature_tests,
    run_regression_tests,
    synthesize_and_verify_task,
    validate_patch_paths,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GENERATED_TASKS_DIR = PROJECT_ROOT / "generated_tasks"
LOCAL_REPO_DIR = PROJECT_ROOT / "repos" / "click"
WORKDIR_ROOT = PROJECT_ROOT / "workdir"
DEFAULT_REPO_URL = "https://github.com/pallets/click"
DEFAULT_REPO_REF = "8.5.1"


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


def list_generated_repo_folders() -> list[str]:
    """Return sorted <owner>__<repo> bundle folder names containing validation reports or tasks."""
    if not GENERATED_TASKS_DIR.is_dir():
        return []
    folders: list[str] = []
    for p in sorted(GENERATED_TASKS_DIR.iterdir()):
        if not p.is_dir() or p.name.startswith("_"):
            continue
        if (p / "validation_report.json").is_file() or any((c / "task.toml").is_file() for c in p.iterdir() if c.is_dir()):
            folders.append(p.name)
    return folders


def load_all_task_metrics() -> dict[str, dict[str, Any]]:
    """Aggregate per-task validation metrics across all generated repository folders."""
    by_id: dict[str, dict[str, Any]] = {}
    if not GENERATED_TASKS_DIR.is_dir():
        return by_id
    report_files = [GENERATED_TASKS_DIR / "validation_report.json", *sorted(GENERATED_TASKS_DIR.glob("*/validation_report.json"))]
    for path in report_files:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            for row in data.get("tasks", []):
                tid = row.get("task_id")
                if tid:
                    by_id[str(tid)] = row
    return by_id


def load_validation_report(repo_folder: str | None = None) -> dict[str, Any]:
    """Load validation_report.json from a specific repo folder or first available bundle."""
    candidates: list[Path] = []
    if repo_folder:
        candidates.append(GENERATED_TASKS_DIR / repo_folder / "validation_report.json")
    candidates.append(GENERATED_TASKS_DIR / "validation_report.json")
    if GENERATED_TASKS_DIR.is_dir():
        candidates.extend(sorted(GENERATED_TASKS_DIR.glob("*/validation_report.json")))
    for report_path in candidates:
        if report_path.is_file():
            return json.loads(report_path.read_text(encoding="utf-8"))
    return {"tasks": []}


def load_validation_markdown(repo_folder: str | None = None) -> str:
    """Read VALIDATION_REPORT.md if present."""
    candidates: list[Path] = []
    if repo_folder:
        candidates.append(GENERATED_TASKS_DIR / repo_folder / "VALIDATION_REPORT.md")
    candidates.append(GENERATED_TASKS_DIR / "VALIDATION_REPORT.md")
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
    cfg_path = task_dir / "tests" / "test_config.json"
    cfg_json = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    configured_feat = str(cfg_json.get("feature_test_file") or "")
    if configured_feat and (task_dir / "tests" / configured_feat).is_file():
        feature_files = [task_dir / "tests" / configured_feat]
    else:
        feature_files = sorted((task_dir / "tests").glob("test_feature_*")) or sorted(
            (task_dir / "tests").glob("TestFeature*")
        )
    feature_test_name = feature_files[0].name if feature_files else "test_feature.py"

    fail_to_pass = _read_json_list(task_dir / "tests" / "fail_to_pass.json")
    pass_to_pass = _read_json_list(task_dir / "tests" / "pass_to_pass.json")
    allowed_failures = _read_json_list(task_dir / "tests" / "allowed_failures.json")

    return {
        "task_id": task_id,
        "task_dir": str(task_dir),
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
        "allowed_failures": allowed_failures,
        "run_eval_py": _read_text(task_dir / "tests" / "run_eval.py"),
        "test_sh": _read_text(task_dir / "tests" / "test.sh"),
    }


def build_task_zip_bytes(task_id: str) -> bytes:
    """Create an in-memory zip bundle of the Harbor task directory."""
    task_dir = _find_task_dir(task_id)
    if task_dir is None or not task_dir.is_dir():
        raise FileNotFoundError(f"Task package not found: {task_id}")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(task_dir.rglob("*")):
            if file_path.is_file():
                arcname = f"{task_id}/{file_path.relative_to(task_dir).as_posix()}"
                zf.write(file_path, arcname=arcname)
    return buf.getvalue()


def prepare_and_check_repo(
    repo_url: str,
    ref: str | None = None,
    *,
    allow_baseline_failures: bool = False,
    timeout_sec: int = 300,
) -> tuple[RepoAnalysis, list[str], PytestSummary]:
    """Clone/checkout a GitHub repo URL, detect environment, run baseline gate, and analyze AST."""
    prepared = prepare_repo(repo_url, ref or None, workdir=WORKDIR_ROOT)
    analysis = analyze_repository(
        prepared.repo_path,
        base_commit=prepared.base_commit,
        repo_slug=prepared.repo_slug,
        repo_url=prepared.repo_url,
        python_exe=Path(sys.executable),
    )
    allowed_failures, baseline_summary = run_baseline_gate(
        analysis.repo_path,
        analysis.base_commit,
        Path(sys.executable),
        analysis.environment,
        allow_failures=allow_baseline_failures,
        timeout_sec=timeout_sec,
    )
    analysis.allowed_failures = allowed_failures
    return analysis, allowed_failures, baseline_summary


def ensure_click_repo() -> Path:
    """Return local repos/click checkout or clone tag 8.5.1 into workdir."""
    if (LOCAL_REPO_DIR / ".git").exists():
        return LOCAL_REPO_DIR
    return prepare_repo(DEFAULT_REPO_URL, DEFAULT_REPO_REF, workdir=WORKDIR_ROOT).repo_path


def run_live_repo_analysis(repo_url: str = DEFAULT_REPO_URL, ref: str = DEFAULT_REPO_REF) -> RepoAnalysis:
    """Run RepoAnalyzer against a validated GitHub HTTPS repository."""
    if repo_url.strip() == DEFAULT_REPO_URL and (not ref or ref.strip() == DEFAULT_REPO_REF) and (LOCAL_REPO_DIR / ".git").exists():
        repo_path = LOCAL_REPO_DIR
        return analyze_repository(
            repo_path,
            repo_slug="pallets/click",
            repo_url=DEFAULT_REPO_URL,
            python_exe=Path(sys.executable),
        )
    prepared = prepare_repo(repo_url, ref or None, workdir=WORKDIR_ROOT)
    return analyze_repository(
        prepared.repo_path,
        base_commit=prepared.base_commit,
        repo_slug=prepared.repo_slug,
        repo_url=prepared.repo_url,
        python_exe=Path(sys.executable),
    )


def estimate_generation_cost_and_time(
    num_tasks: int,
    *,
    solver_attempts: int = 3,
    enable_spec_judge: bool = True,
    enable_blind_solver: bool = True,
) -> dict[str, Any]:
    """Estimate Gemini API call count, approximate token cost, and wall-clock time before generation."""
    per_task_calls = 1  # synthesis
    if enable_spec_judge:
        per_task_calls += 1
    if enable_blind_solver:
        per_task_calls += solver_attempts
    total_calls = 1 + num_tasks * per_task_calls  # +1 planner batch
    est_usd_low = round(total_calls * 0.002, 3)
    est_usd_high = round(total_calls * 0.012, 3)
    est_min_low = max(1, round((num_tasks * (25 + (solver_attempts * 15 if enable_blind_solver else 0))) / 60))
    est_min_high = max(2, est_min_low * 2)
    return {
        "total_llm_calls": total_calls,
        "estimated_cost_usd": f"${est_usd_low:.3f} – ${est_usd_high:.3f} (Gemini Flash tier)",
        "estimated_minutes": f"{est_min_low} – {est_min_high} min",
    }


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


def run_wizard_plan(
    analysis: RepoAnalysis,
    *,
    api_key: str,
    num_tasks: int,
    primary_model: str,
    exclude_slugs: set[str] | None = None,
    exclude_subsystems: set[str] | None = None,
) -> tuple[list[PlannedTask], str]:
    """Generate a batch of editable feature task proposals."""
    models = [primary_model] + [m for m in DEFAULT_MODEL_CHAIN if m != primary_model]
    client = GeminiClient(models, api_key=api_key)
    return plan_feature_tasks(
        client,
        analysis,
        num_tasks=num_tasks,
        exclude_slugs=exclude_slugs,
        exclude_subsystems=exclude_subsystems,
    )


def run_wizard_verify_single(
    analysis: RepoAnalysis,
    planned: PlannedTask,
    *,
    api_key: str,
    primary_model: str,
    solver_attempts: int = 3,
    enable_spec_judge: bool = True,
    enable_blind_solver: bool = True,
    max_repairs: int = 2,
    progress_cb: Any | None = None,
) -> tuple[VerifiedTask, Path]:
    """Synthesize, verify through all gates, and package one planned task."""
    def _notify(msg: str) -> None:
        if progress_cb is not None:
            progress_cb(msg)

    models = [primary_model] + [m for m in DEFAULT_MODEL_CHAIN if m != primary_model]
    gen_llm = GeminiClient(models, api_key=api_key)
    judge_llm = GeminiClient(list(DEFAULT_JUDGE_MODEL_CHAIN), api_key=api_key)
    solver_llm = GeminiClient(list(DEFAULT_SOLVER_MODEL_CHAIN), api_key=api_key)

    _notify(f"Synthesizing & verifying `{planned.task_slug}` (gates: nop, oracle, regression, AST mutation, judge, blind solver)...")
    vt = synthesize_and_verify_task(
        gen_llm,
        repo_path=analysis.repo_path,
        base_commit=analysis.base_commit,
        planned=planned,
        baseline_tests=analysis.collected_tests,
        python_exe=Path(sys.executable),
        max_repair_attempts=max_repairs,
        env_spec=analysis.environment,
        allowed_failures=analysis.allowed_failures,
        judge_llm=judge_llm,
        solver_llm=solver_llm,
        solver_attempts=solver_attempts,
        enable_spec_judge=enable_spec_judge,
        enable_blind_solver=enable_blind_solver,
    )
    owner_repo = analysis.repo_slug.replace("/", "__")
    out_dir = GENERATED_TASKS_DIR / owner_repo
    cfg = FactoryConfig(
        repo_path=analysis.repo_path,
        output_dir=out_dir,
        base_commit=analysis.base_commit,
        repo_slug=analysis.repo_slug,
        repo_url=analysis.repo_url,
        repo_license=analysis.license_name,
        language=analysis.environment.language,
        python_version=analysis.environment.python_version,
        docker_base_image=analysis.environment.docker_base_image,
        install_command=analysis.environment.install_command,
        test_runner=analysis.environment.test_runner,
        test_paths=list(analysis.environment.test_paths),
    )
    task_dir, _ = package_harbor_task(cfg, vt, analysis.base_commit, allowed_failures=analysis.allowed_failures)
    _notify(f"Packaged `{task_dir.name}` cleanly.")
    return vt, task_dir


def evaluate_user_submission(
    task_id: str,
    *,
    patch_text: str = "",
    branch_repo_url: str = "",
    branch_ref: str = "",
) -> dict[str, Any]:
    """Apply a solver's patch or GitHub branch on a fresh checkout and run Harbor tests."""
    pkg = load_task_package(task_id)
    meta = pkg.get("task_toml", {}).get("metadata", {})
    repo_url = str(meta.get("repo_url") or DEFAULT_REPO_URL)
    base_commit = str(meta.get("base_commit") or "")
    if not base_commit:
        raise ValueError(f"Task {task_id} is missing metadata.base_commit.")

    # Obtain local repository matching repo_url
    if repo_url == DEFAULT_REPO_URL and (LOCAL_REPO_DIR / ".git").exists():
        repo_path = LOCAL_REPO_DIR
    else:
        prep = prepare_repo(repo_url, base_commit, workdir=WORKDIR_ROOT)
        repo_path = prep.repo_path

    env_spec: EnvironmentSpec | None = None
    try:
        from task_factory.repo_analyzer import detect_environment

        env_spec = detect_environment(repo_path)
    except Exception:
        env_spec = None

    with tempfile.TemporaryDirectory(prefix=f"submit_{task_id}_") as tmp_root:
        tmp_path = Path(tmp_root)
        worktree = tmp_path / "repo"
        _create_isolated_checkout(repo_path, base_commit, worktree)

        if patch_text.strip():
            validate_patch_paths(worktree, patch_text)
            patch_file = tmp_path / "candidate.patch"
            patch_file.write_text(patch_text, encoding="utf-8", newline="\n")
            chk = _run_cmd(["git", "-C", str(worktree), "apply", "--check", str(patch_file)], cwd=worktree)
            if chk.returncode != 0:
                raise ValueError(f"Patch failed to apply cleanly:\n{chk.stderr or chk.stdout}")
            _run_cmd(["git", "-C", str(worktree), "apply", str(patch_file)], cwd=worktree, check=True)
        elif branch_repo_url.strip() and branch_ref.strip():
            canon_url, _, _ = validate_github_https_url(branch_repo_url)
            _run_cmd(["git", "-C", str(worktree), "fetch", f"{canon_url}.git", branch_ref.strip()], cwd=worktree, check=True)
            diff_res = _run_cmd(
                ["git", "-C", str(worktree), "diff", base_commit, "FETCH_HEAD"],
                cwd=worktree,
                check=True,
            )
            validate_patch_paths(worktree, diff_res.stdout)
            _run_cmd(["git", "-C", str(worktree), "checkout", "--force", "FETCH_HEAD"], cwd=worktree, check=True)
        else:
            raise ValueError("Upload/paste a unified diff patch OR provide a GitHub repo URL + branch/tag.")

        applied_diff = _run_cmd(["git", "-C", str(worktree), "diff", base_commit], cwd=worktree).stdout
        test_root = env_spec.test_paths[0] if (env_spec and env_spec.test_paths) else "tests"
        feat_name = pkg["feature_test_name"]
        rel_test = feat_name if test_root == "." else f"{test_root.rstrip('/')}/{feat_name}"
        dest_test = worktree / rel_test
        dest_test.parent.mkdir(parents=True, exist_ok=True)
        dest_test.write_text(pkg["feature_test_code"], encoding="utf-8", newline="\n")

        feat_summary = run_feature_tests(
            worktree,
            Path(sys.executable),
            rel_test,
            tmp_path / "feat.xml",
            env_spec=env_spec,
        )
        allowed = set(pkg.get("allowed_failures") or [])
        reg_targets = env_spec.test_paths if env_spec and env_spec.test_paths else ["tests"]
        reg_summary = run_regression_tests(
            worktree,
            Path(sys.executable),
            reg_targets,
            tmp_path / "reg.xml",
            feature_test_rel=rel_test,
            excluded_set=allowed,
            env_spec=env_spec,
        )
        reward = compute_reward(feat_summary, reg_summary)

        per_test: list[dict[str, str]] = []
        for nid in feat_summary.passing_nodeids:
            per_test.append({"Test": nid, "Suite": "fail_to_pass", "Status": "PASS"})
        for nid in feat_summary.failing_nodeids:
            per_test.append({"Test": nid, "Suite": "fail_to_pass", "Status": "FAIL"})

        return {
            "reward": reward,
            "feature_summary": feat_summary,
            "regression_summary": reg_summary,
            "per_test": per_test,
            "applied_diff": applied_diff or patch_text,
        }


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
    existing_slugs = {t.split("__", 1)[-1] for t in list_generated_task_ids()}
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
