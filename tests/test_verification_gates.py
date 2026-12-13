"""Unit tests for Task 2 non-circular verification gates (blind solver, spec judge, overfit, pinning)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from task_factory.gates import (
    BlindSolverProposal,
    SpecCoverageAndOverfitJudgment,
    evaluate_spec_and_overfit,
    find_overfit_heuristics,
    measure_difficulty,
)
from task_factory.llm import GeminiClient, LLMGenerationError, pick_distinct_model
from task_factory.planner import PlannedTask
from task_factory.repo_analyzer import detect_environment
from task_factory.synthesizer import FileEdit, SynthesizedTask
from task_factory.verifier import synthesize_and_verify_task


def _make_sample_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "mini_lib"
    (repo / "src" / "mini").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "src" / "mini" / "__init__.py").write_text(
        "def greet(name: str) -> str:\n    return f'hi {name}'\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_mini.py").write_text(
        "from mini import greet\n\ndef test_greet():\n    assert greet('world') == 'hi world'\n",
        encoding="utf-8",
    )
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "mini"\nrequires-python = ">=3.11"\n'
        '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "baseline"], cwd=repo, check=True, capture_output=True)
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    return repo, sha


class _StubLLM:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.prompts: list[tuple[str, str, str | None]] = []
        self.call_history: list[dict[str, Any]] = []

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[Any],
        preferred_model: str | None = None,
        allow_fallback: bool | None = None,
    ) -> tuple[Any, str]:
        self.prompts.append((schema.__name__, user_prompt, preferred_model))
        return self.handler(schema, user_prompt, preferred_model)


def _sample_plan() -> PlannedTask:
    return PlannedTask(
        task_slug="loud_greet",
        title="Add uppercase flag to greet",
        subsystem="formatting",
        difficulty="easy",
        feature_summary="Add upper: bool = False to greet().",
        behavior_rules=["When upper=True, return uppercased greeting."],
        target_files=["src/mini/__init__.py"],
        reference_test_files=["tests/test_mini.py"],
        novelty_rationale="Extends greet formatting.",
    )


def _good_synth() -> SynthesizedTask:
    return SynthesizedTask(
        instruction_md="# loud_greet\nUpdate `greet(name: str, upper: bool = False) -> str` to return uppercase when `upper=True`.",
        edits=[
            FileEdit(
                path="src/mini/__init__.py",
                search="def greet(name: str) -> str:\n    return f'hi {name}'",
                replace="def greet(name: str, upper: bool = False) -> str:\n    out = f'hi {name}'\n    return out.upper() if upper else out",
            )
        ],
        test_code=(
            "from mini import greet\n\n"
            "def test_upper_true():\n    assert greet('bob', upper=True) == 'HI BOB'\n\n"
            "def test_upper_empty():\n    assert greet('', upper=True) == 'HI '\n\n"
            "def test_upper_mixed():\n    assert greet('Alice', upper=True) == 'HI ALICE'\n"
        ),
    )


def test_overfit_heuristics_and_spec_judge_flag_untraced_behavior() -> None:
    spec = "Implement `divide(a, b)` returning `a / b` and raising ValueError on zero."
    tests = (
        "import pytest\n"
        "def test_msg(obj):\n"
        "    with pytest.raises(ValueError, match='secret internal divide fault'):\n"
        "        obj._private_div(1, 0)\n"
    )
    findings = find_overfit_heuristics(spec, tests)
    assert any("secret internal divide fault" in f for f in findings)
    assert any("_private_div" in f for f in findings)

    judge = _StubLLM(
        lambda schema, prompt, model: (
            SpecCoverageAndOverfitJudgment(
                untraced_assertions=["test_extra asserts undocumented rounding mode"],
                overfit_findings=[],
                summary="Untraced rounding assertion found.",
                passed=False,
            ),
            model or "gemini-3.5-flash",
        )
    )
    judgment, model_used = evaluate_spec_and_overfit(
        judge,  # type: ignore[arg-type]
        instruction_md=spec,
        test_code=tests,
        generator_model="gemini-3.5-flash-lite",
        judge_models=["gemini-3.5-flash-lite", "gemini-3.5-flash"],
    )
    assert model_used == "gemini-3.5-flash"
    assert not judgment.passed
    assert judgment.untraced_assertions


def test_blind_solver_gate_rejects_trivial_and_unsolvable_and_measures_difficulty(tmp_path: Path) -> None:
    repo, sha = _make_sample_repo(tmp_path)
    env_spec = detect_environment(repo)
    planned = _sample_plan()

    good_edit = _good_synth().edits[0]
    bad_edit = FileEdit(
        path="src/mini/__init__.py",
        search="def greet(name: str) -> str:\n    return f'hi {name}'",
        replace="def greet(name: str, upper: bool = False) -> str:\n    return f'hi {name}'",
    )

    gen_llm = _StubLLM(lambda schema, prompt, model: (_good_synth(), "gemini-3.5-flash-lite"))
    judge_llm = _StubLLM(
        lambda schema, prompt, model: (
            SpecCoverageAndOverfitJudgment(passed=True, summary="All tests trace to spec."),
            "gemini-3.5-flash",
        )
    )

    # 1. Trivial: 3/3 passes -> rejected
    trivial_solver = _StubLLM(lambda s, p, m: (BlindSolverProposal(edits=[good_edit]), "gemini-3.7-flash"))
    with pytest.raises(RuntimeError, match="blind_solver_trivial"):
        synthesize_and_verify_task(
            gen_llm,  # type: ignore[arg-type]
            repo_path=repo,
            base_commit=sha,
            planned=planned,
            baseline_tests=["tests/test_mini.py::test_greet"],
            python_exe=Path(sys.executable),
            max_repair_attempts=0,
            env_spec=env_spec,
            judge_llm=judge_llm,  # type: ignore[arg-type]
            solver_llm=trivial_solver,  # type: ignore[arg-type]
            solver_attempts=3,
        )

    # 2. Unsolvable: 0/3 passes -> rejected
    unsolvable_solver = _StubLLM(lambda s, p, m: (BlindSolverProposal(edits=[bad_edit]), "gemini-3.7-flash"))
    with pytest.raises(RuntimeError, match="blind_solver_unsolvable"):
        synthesize_and_verify_task(
            gen_llm,  # type: ignore[arg-type]
            repo_path=repo,
            base_commit=sha,
            planned=planned,
            baseline_tests=["tests/test_mini.py::test_greet"],
            python_exe=Path(sys.executable),
            max_repair_attempts=0,
            env_spec=env_spec,
            judge_llm=judge_llm,  # type: ignore[arg-type]
            solver_llm=unsolvable_solver,  # type: ignore[arg-type]
            solver_attempts=3,
        )

    # 3. Non-trivial & solvable (1/3 passes -> measured difficulty "hard") + verify isolation
    calls = {"n": 0}

    def mixed_handler(s: type[Any], p: str, m: str | None) -> tuple[Any, str]:
        calls["n"] += 1
        edit = good_edit if calls["n"] == 2 else bad_edit
        return BlindSolverProposal(edits=[edit]), "gemini-3.7-flash"

    mixed_solver = _StubLLM(mixed_handler)
    vt = synthesize_and_verify_task(
        gen_llm,  # type: ignore[arg-type]
        repo_path=repo,
        base_commit=sha,
        planned=planned,
        baseline_tests=["tests/test_mini.py::test_greet"],
        python_exe=Path(sys.executable),
        max_repair_attempts=0,
        env_spec=env_spec,
        judge_llm=judge_llm,  # type: ignore[arg-type]
        solver_llm=mixed_solver,  # type: ignore[arg-type]
        solver_attempts=3,
    )
    assert vt.gate_eval is not None
    assert vt.gate_eval.blind_solver_passes == 1
    assert vt.gate_eval.blind_solver_attempts == 3
    assert vt.measured_difficulty == "hard"
    assert vt.models_by_stage["synthesizer"] == "gemini-3.5-flash-lite"
    assert vt.models_by_stage["judge"] == "gemini-3.5-flash"
    assert vt.models_by_stage["blind_solver"] == "gemini-3.7-flash"
    # Blind solver NEVER sees hidden feature test assertions
    for _, solver_prompt, _ in mixed_solver.prompts:
        assert "test_upper_alice" not in solver_prompt.lower()
        assert "test_upper_empty" not in solver_prompt


def test_model_pinning_and_explicit_fallback_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    assert pick_distinct_model("m1", ["m1", "m2", "m3"]) == ["m2", "m3"]
    assert measure_difficulty(0.33) == "hard"
    assert measure_difficulty(0.67) == "medium"
    assert measure_difficulty(1.0) == "easy"

    client = GeminiClient(["m1", "m2"], api_key="dummy-key", pinned_model="m1", allow_fallback=False)

    def fail_m1(model_name: str, sys_p: str, usr_p: str, schema: type[Any]) -> Any:
        if model_name == "m1":
            raise RuntimeError("m1 unavailable")
        return SpecCoverageAndOverfitJudgment(passed=True, summary="ok")

    monkeypatch.setattr(client, "_invoke_model", fail_m1)
    with pytest.raises(LLMGenerationError, match="allow_fallback=False"):
        client.generate_structured(
            system_prompt="s",
            user_prompt="u",
            schema=SpecCoverageAndOverfitJudgment,
            max_retries_per_model=1,
        )

    res, used = client.generate_structured(
        system_prompt="s",
        user_prompt="u",
        schema=SpecCoverageAndOverfitJudgment,
        max_retries_per_model=1,
        allow_fallback=True,
    )
    assert used == "m2"
    assert res.passed is True
    success_rec = client.call_history[-1]
    assert success_rec["fallback_used"] is True
    assert success_rec["fallback_from"] == "m1"
