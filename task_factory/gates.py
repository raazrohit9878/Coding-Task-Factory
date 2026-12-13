"""Non-circular verification gates: blind solver, spec-coverage judge, and overfit checks."""

from __future__ import annotations

import ast
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field

from task_factory.llm import GeminiClient, pick_distinct_model
from task_factory.repo_analyzer import EnvironmentSpec
from task_factory.synthesizer import FileEdit


class SpecCoverageAndOverfitJudgment(BaseModel):
    """Structured LLM-judge verdict checking assertion traceability and overfit."""

    untraced_assertions: list[str] = Field(
        default_factory=list,
        description="Test functions or assertions not backed by an explicit requirement in instruction.md.",
    )
    overfit_findings: list[str] = Field(
        default_factory=list,
        description="Assertions checking exact unmentioned internal names, signatures, or error messages absent from instruction.md.",
    )
    summary: str = Field(..., description="Short rationale summarizing spec coverage and overfit checks.")
    passed: bool = Field(..., description="True only if both untraced_assertions and overfit_findings are empty.")


class BlindSolverProposal(BaseModel):
    """Independent solution edits proposed solely from instruction.md and repo baseline."""

    edits: list[FileEdit] = Field(
        ...,
        description="Exact search-and-replace edits implementing instruction.md.",
    )
    notes: str = Field(default="", description="Brief reasoning notes.")


@dataclass(slots=True)
class GateEvaluation:
    """Combined non-circular verification report for a generated task."""

    spec_coverage_passed: bool
    overfit_passed: bool
    untraced_assertions: list[str] = field(default_factory=list)
    overfit_findings: list[str] = field(default_factory=list)
    judge_model: str = ""
    judge_summary: str = ""
    blind_solver_attempts: int = 0
    blind_solver_passes: int = 0
    blind_solver_pass_rate: float | None = None
    blind_solver_model: str = ""
    measured_difficulty: str = "medium"
    blind_solver_details: list[dict[str, str | bool]] = field(default_factory=list)


_JUDGE_SYSTEM_PROMPT = """You are a strict software benchmark auditor checking for circular or leaky evaluation tests.
Compare instruction.md against test_code carefully:
1. Spec coverage: Every test function and assertion in test_code MUST correspond to a behavior explicitly specified in instruction.md. Flag any assertion testing undocumented behavior under untraced_assertions.
2. Overfit check: Flag any assertion checking exact private/helper symbol names, exact parameter names not stated in instruction.md, or exact substring error messages not promised in instruction.md under overfit_findings.
Return passed=true ONLY when BOTH untraced_assertions and overfit_findings are empty."""

_BLIND_SOLVER_SYSTEM_PROMPT = """You are an independent software engineer solving a programming benchmark task.
You are given ONLY instruction.md and repository baseline files (no reference patch, no hidden tests).
Propose clean, minimal FileEdit search-and-replace changes implementing every requirement in instruction.md."""


def measure_difficulty(pass_rate: float | None, fallback: str = "medium") -> str:
    """Compute empirical difficulty tier from blind-solver pass rate."""
    if pass_rate is None:
        return fallback
    if pass_rate <= 0.35:
        return "hard"
    if pass_rate <= 0.70:
        return "medium"
    return "easy"


def find_overfit_heuristics(instruction_md: str, test_code: str) -> list[str]:
    """Detect deterministic signs of overfit (unmentioned error message matches or private symbol asserts)."""
    findings: list[str] = []
    lower_spec = instruction_md.lower()
    try:
        tree = ast.parse(test_code)
    except SyntaxError:
        return findings

    for node in ast.walk(tree):
        # 1. pytest.raises(..., match="exact string") not present in instruction.md
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == "match" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    literal = kw.value.value.strip()
                    if len(literal) >= 6 and literal.lower() not in lower_spec:
                        findings.append(
                            f"match={literal!r} asserts an exact message regex not mentioned in instruction.md"
                        )
        # 2. Private symbol accesses (_foo) asserted directly in tests when absent from instruction.md
        if isinstance(node, ast.Attribute) and node.attr.startswith("_") and not node.attr.startswith("__"):
            if node.attr not in instruction_md and re.match(r"^_[a-zA-Z][a-zA-Z0-9_]*$", node.attr):
                findings.append(
                    f"Accesses private attribute `{node.attr}` not specified in instruction.md"
                )
    return sorted(set(findings))


def evaluate_spec_and_overfit(
    judge_llm: GeminiClient,
    *,
    instruction_md: str,
    test_code: str,
    generator_model: str,
    judge_models: list[str],
    allow_fallback: bool = True,
) -> tuple[SpecCoverageAndOverfitJudgment, str]:
    """Run deterministic overfit scan + independent LLM judge spec-coverage/overfit audit."""
    heuristic_overfit = find_overfit_heuristics(instruction_md, test_code)
    candidates = pick_distinct_model(generator_model, judge_models)
    preferred = candidates[0] if candidates else None

    user_prompt = (
        f"=== instruction.md ===\n{instruction_md}\n\n"
        f"=== test_code ===\n{test_code}\n"
    )
    judgment, judge_used = judge_llm.generate_structured(
        system_prompt=_JUDGE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=SpecCoverageAndOverfitJudgment,
        preferred_model=preferred,
        allow_fallback=allow_fallback,
    )
    combined_overfit = list(dict.fromkeys([*judgment.overfit_findings, *heuristic_overfit]))
    final_passed = judgment.passed and not judgment.untraced_assertions and not combined_overfit
    merged = judgment.model_copy(
        update={
            "overfit_findings": combined_overfit,
            "passed": final_passed,
        }
    )
    return merged, judge_used


def _collect_blind_repo_context(repo_path: Path, target_files: list[str]) -> str:
    sections: list[str] = []
    for rel in target_files:
        p = repo_path / rel
        if p.is_file():
            content = p.read_text(encoding="utf-8", errors="replace")
            sections.append(f"=== {rel} ===\n{content}")
    if not sections:
        for py in sorted(repo_path.rglob("*.py"))[:6]:
            if ".git" not in py.parts and "tests" not in py.parts:
                rel = py.relative_to(repo_path).as_posix()
                sections.append(f"=== {rel} ===\n{py.read_text(encoding='utf-8', errors='replace')[:6000]}")
    return "\n\n".join(sections)


def run_blind_solver_gate(
    solver_llm: GeminiClient,
    *,
    repo_path: Path,
    base_commit: str,
    instruction_md: str,
    target_files: list[str],
    feature_test_rel: str,
    test_code: str,
    python_exe: Path,
    env_spec: EnvironmentSpec | None,
    allowed_failures: list[str] | None,
    generator_model: str,
    solver_models: list[str],
    attempts: int = 3,
    allow_fallback: bool = True,
    timeout_sec: int = 300,
) -> tuple[int, int, float, str, list[dict[str, str | bool]]]:
    """Run ``attempts`` blind solver tries seeing ONLY instruction.md + baseline repo."""
    from task_factory.verifier import (
        _create_isolated_checkout,
        _run_pytest_with_junit,
        apply_edits_to_tree,
        compute_reward,
    )

    if attempts < 1:
        raise ValueError("blind solver attempts must be >= 1")

    candidates = pick_distinct_model(generator_model, solver_models)
    preferred = candidates[0] if candidates else None
    context = _collect_blind_repo_context(repo_path, target_files)
    passes = 0
    model_used = preferred or ""
    details: list[dict[str, str | bool]] = []
    excluded_set = set(allowed_failures or [])

    for attempt_idx in range(1, attempts + 1):
        prompt = (
            f"Attempt {attempt_idx}/{attempts}.\n\n"
            f"=== instruction.md ===\n{instruction_md}\n\n"
            f"=== Repository Source Files ===\n{context}\n"
        )
        try:
            proposal, model_used = solver_llm.generate_structured(
                system_prompt=_BLIND_SOLVER_SYSTEM_PROMPT,
                user_prompt=prompt,
                schema=BlindSolverProposal,
                preferred_model=preferred,
                allow_fallback=allow_fallback,
            )
        except Exception as exc:
            details.append({"attempt": str(attempt_idx), "passed": False, "reason": f"LLM error: {exc}"})
            continue

        with tempfile.TemporaryDirectory(prefix=f"blind_solver_{attempt_idx}_") as tmp_root:
            tmp_path = Path(tmp_root)
            worktree = tmp_path / "repo"
            _create_isolated_checkout(repo_path, base_commit, worktree)
            edit_errors = apply_edits_to_tree(worktree, proposal.edits)
            if edit_errors:
                details.append({"attempt": str(attempt_idx), "passed": False, "reason": "; ".join(edit_errors)})
                continue

            dest_test = worktree / feature_test_rel
            dest_test.parent.mkdir(parents=True, exist_ok=True)
            dest_test.write_text(test_code, encoding="utf-8", newline="\n")

            feat_sum = _run_pytest_with_junit(
                worktree, python_exe, [feature_test_rel], tmp_path / "feat.xml",
                env_spec=env_spec, timeout_sec=timeout_sec,
            )
            reg_targets = env_spec.test_paths if env_spec and env_spec.test_paths else ["tests"]
            extra = [f"--ignore={feature_test_rel}"] + [f"--deselect={n}" for n in excluded_set]
            reg_sum = _run_pytest_with_junit(
                worktree, python_exe, reg_targets, tmp_path / "reg.xml",
                extra_args=extra, env_spec=env_spec, timeout_sec=timeout_sec,
            )
            reward = compute_reward(feat_sum, reg_sum)
            ok = reward == 1.0
            if ok:
                passes += 1
            details.append(
                {
                    "attempt": str(attempt_idx),
                    "passed": ok,
                    "reason": f"reward={reward} (feature {feat_sum.passed}/{feat_sum.total}, reg_failed={reg_sum.failed})",
                }
            )

    pass_rate = round(passes / attempts, 4)
    return attempts, passes, pass_rate, model_used, details
