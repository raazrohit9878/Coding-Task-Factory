"""Validation evidence and metrics reporting."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from task_factory.verifier import VerifiedTask


def write_run_manifest(
    output_dir: Path,
    *,
    repo_url: str,
    repo_slug: str,
    base_commit: str,
    python_version: str,
    install_command: str,
    test_runner: str,
    test_paths: list[str],
    models: dict[str, Any],
    limits: dict[str, Any],
    allowed_failures: list[str],
    started_at: str,
    finished_at: str,
    task_ids: list[str],
) -> Path:
    """Write ``run_manifest.json`` capturing provenance, env detection, models, and timestamps."""
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "run_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "repo_url": repo_url,
                "repo_slug": repo_slug,
                "base_commit": base_commit,
                "python_version": python_version,
                "install_command": install_command,
                "test_runner": test_runner,
                "test_paths": test_paths,
                "models": models,
                "limits": limits,
                "allowed_baseline_failures": allowed_failures,
                "started_at": started_at,
                "finished_at": finished_at,
                "task_ids": task_ids,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return manifest_path


def write_validation_reports(
    output_dir: Path,
    *,
    repo_slug: str,
    base_commit: str,
    verified_tasks: list[VerifiedTask],
    task_dirs: list[Path],
    llm_history: list[dict[str, str | float | bool]],
) -> tuple[Path, Path]:
    """Write machine-readable JSON and human-readable Markdown validation reports."""
    output_dir.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(UTC).isoformat()

    records: list[dict[str, Any]] = []
    for vt, tdir in zip(verified_tasks, task_dirs, strict=True):
        diff_value = vt.measured_difficulty or vt.planned.difficulty
        records.append(
            {
                "task_id": tdir.name,
                "task_dir": str(tdir),
                "title": vt.planned.title,
                "subsystem": vt.planned.subsystem,
                "difficulty": diff_value,
                "model_used": vt.model_used,
                "models_by_stage": vt.models_by_stage,
                "repair_attempts": vt.repair_attempts,
                "fail_to_pass_count": len(vt.fail_to_pass),
                "pass_to_pass_count": len(vt.pass_to_pass),
                "nop_reward": vt.nop_reward,
                "nop_feature": {
                    "passed": vt.nop_feature.passed,
                    "failed": vt.nop_feature.failed,
                    "errors": vt.nop_feature.errors,
                    "total": vt.nop_feature.total,
                },
                "oracle_reward": vt.oracle_reward,
                "oracle_feature": {
                    "passed": vt.oracle_feature.passed,
                    "failed": vt.oracle_feature.failed,
                    "errors": vt.oracle_feature.errors,
                    "total": vt.oracle_feature.total,
                },
                "oracle_regression": {
                    "passed": vt.oracle_regression.passed,
                    "failed": vt.oracle_regression.failed,
                    "errors": vt.oracle_regression.errors,
                    "skipped": vt.oracle_regression.skipped,
                    "total": vt.oracle_regression.total,
                },
                "mutation_testing": asdict(vt.mutation),
                "verification_gates": asdict(vt.gate_eval) if vt.gate_eval is not None else None,
            }
        )

    json_path = output_dir / "validation_report.json"
    json_path.write_text(
        json.dumps(
            {
                "generated_at": generated_at,
                "repo": repo_slug,
                "base_commit": base_commit,
                "tasks": records,
                "llm_calls": llm_history,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    md_lines = [
        "# Validation Evidence Report",
        "",
        f"- **Generated At (UTC):** `{generated_at}`",
        f"- **Repository:** `{repo_slug}`",
        f"- **Base Commit:** `{base_commit}`",
        f"- **Tasks Generated & Verified:** `{len(records)}`",
        "",
        "## Task Validation Matrix",
        "",
        "| Task ID | Subsystem | Measured Difficulty | `nop` | `oracle` | Feature Tests | Regression Suite | Mutation Kill | Blind Solver | Spec & Overfit | Repairs |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for rec in records:
        of = rec["oracle_feature"]
        oreg = rec["oracle_regression"]
        mut = rec["mutation_testing"]
        mut_str = f"{mut['killed_mutants']}/{mut['total_mutants']} ({mut['kill_rate']:.0%})"
        vg = rec.get("verification_gates") or {}
        if vg and vg.get("blind_solver_attempts", 0) > 0:
            bs_str = f"{vg['blind_solver_passes']}/{vg['blind_solver_attempts']} ({vg['blind_solver_pass_rate']:.0%})"
        else:
            bs_str = "n/a"
        judge_str = (
            "PASS"
            if (not vg or (vg.get("spec_coverage_passed", True) and vg.get("overfit_passed", True)))
            else "FLAGGED"
        )
        md_lines.append(
            f"| `{rec['task_id']}` | {rec['subsystem']} | {rec['difficulty']} | "
            f"`{rec['nop_reward']}` | `{rec['oracle_reward']}` | "
            f"{of['passed']}/{of['total']} passed | "
            f"{oreg['passed']} passed, {oreg['failed']} failed | "
            f"{mut_str} | {bs_str} | {judge_str} | {rec['repair_attempts']} |"
        )

    md_lines.extend(["", "## Mutation Testing Details", ""])
    for rec in records:
        md_lines.append(f"### `{rec['task_id']}` ({rec['title']})")
        for detail in rec["mutation_testing"]["details"]:
            status = "KILLED" if detail["killed"] else "SURVIVED"
            md_lines.append(f"- **[{status}]** `{detail['file']}` — {detail['mutation']}")
        md_lines.append("")

    md_path = output_dir / "VALIDATION_REPORT.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return json_path, md_path
