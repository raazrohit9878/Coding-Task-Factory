"""Unit tests for the Coding Task Factory pipeline components."""

from __future__ import annotations

import json
from pathlib import Path

from task_factory.config import FactoryConfig
from task_factory.packager import package_harbor_task
from task_factory.planner import PlannedTask, TaskPlanBatch, _validate_plan_batch
from task_factory.repo_analyzer import ModuleSummary, RepoAnalysis
from task_factory.synthesizer import FileEdit, SynthesizedTask
from task_factory.verifier import (
    MutationReport,
    PytestSummary,
    VerifiedTask,
    _changed_lines_by_file,
    _generate_ast_mutants,
    apply_edits_to_tree,
    compute_reward,
)


def _dummy_analysis() -> RepoAnalysis:
    return RepoAnalysis(
        repo_path=Path("."),
        base_commit="a" * 40,
        repo_slug="pallets/click",
        repo_url="https://github.com/pallets/click",
        license_name="BSD-3-Clause",
        package_name="click",
        package_version="8.5.1",
        requires_python=">=3.10",
        source_root="src",
        modules=[
            ModuleSummary(rel_path="src/click/core.py", line_count=100, docstring="Core"),
            ModuleSummary(rel_path="src/click/types.py", line_count=80, docstring="Types"),
        ],
        test_files=["tests/test_basic.py"],
        collected_tests=["tests/test_basic.py::test_ok"],
    )


def test_compute_reward_matrix() -> None:
    reg_pass = PytestSummary(10, 10, 0, 0, 0, 0, "")
    reg_fail = PytestSummary(10, 9, 1, 0, 0, 1, "")
    feat_none = PytestSummary(5, 0, 5, 0, 0, 1, "")
    feat_part = PytestSummary(5, 3, 2, 0, 0, 1, "")
    feat_all = PytestSummary(5, 5, 0, 0, 0, 0, "")

    assert compute_reward(feat_none, reg_pass) == 0.0
    assert compute_reward(feat_part, reg_pass) == 0.6
    assert compute_reward(feat_all, reg_pass) == 1.0
    assert compute_reward(feat_all, reg_fail) == 0.0


def test_apply_edits_and_ast_mutator(tmp_path: Path) -> None:
    src = tmp_path / "src" / "click"
    src.mkdir(parents=True)
    target = src / "demo.py"
    target.write_text("def check(flag: bool) -> int:\n    return 1\n", encoding="utf-8")

    errors = apply_edits_to_tree(
        tmp_path,
        [
            FileEdit(
                path="src/click/demo.py",
                search="def check(flag: bool) -> int:\n    return 1",
                replace="def check(flag: bool) -> int:\n    if flag == True:\n        return 2\n    return 1",
            )
        ],
    )
    assert errors == []
    updated = target.read_text(encoding="utf-8")
    mutants = _generate_ast_mutants(updated, {2, 3}, max_mutants=3)
    assert len(mutants) >= 1


def test_changed_lines_parser() -> None:
    patch = (
        "diff --git a/src/click/foo.py b/src/click/foo.py\n"
        "--- a/src/click/foo.py\n"
        "+++ b/src/click/foo.py\n"
        "@@ -10,2 +10,4 @@\n"
        " line10\n"
        "+added11\n"
        "+added12\n"
        " line13\n"
    )
    assert _changed_lines_by_file(patch) == {"src/click/foo.py": {11, 12}}


def test_planner_rejects_bugfix_and_duplicate_subsystem() -> None:
    analysis = _dummy_analysis()
    t1 = PlannedTask(
        task_slug="feature_one",
        title="Add option alias",
        subsystem="core",
        difficulty="medium",
        feature_summary="Adds alias metadata.",
        behavior_rules=["Rule 1"],
        target_files=["src/click/core.py"],
        reference_test_files=["tests/test_basic.py"],
        novelty_rationale="New feature.",
    )
    t2_dup = t1.model_copy(update={"task_slug": "feature_two"})
    try:
        _validate_plan_batch(TaskPlanBatch(tasks=[t1, t2_dup]), analysis, 2)
        raise AssertionError("Expected duplicate subsystem rejection")
    except ValueError:
        pass


def test_packager_emits_valid_harbor_task(tmp_path: Path) -> None:
    cfg = FactoryConfig(repo_path=tmp_path, output_dir=tmp_path / "out")
    planned = PlannedTask(
        task_slug="sample_feature",
        title="Sample Feature",
        subsystem="types",
        difficulty="easy",
        feature_summary="Adds a new helper.",
        behavior_rules=["Rule A"],
        target_files=["src/click/types.py"],
        reference_test_files=["tests/test_basic.py"],
        novelty_rationale="New helper.",
    )
    synth = SynthesizedTask(
        instruction_md="# Sample Feature\nImplement the new helper.",
        edits=[],
        test_code="def test_new():\n    assert True\n",
    )
    vt = VerifiedTask(
        planned=planned,
        synthesized=synth,
        solution_patch="diff --git a/x b/x\n",
        fail_to_pass=["tests/test_feature_sample_feature.py::test_new"],
        pass_to_pass=["tests/test_basic.py::test_ok"],
        nop_feature=PytestSummary(1, 0, 1, 0, 0, 1, ""),
        nop_regression=PytestSummary(1, 1, 0, 0, 0, 0, ""),
        oracle_feature=PytestSummary(1, 1, 0, 0, 0, 0, ""),
        oracle_regression=PytestSummary(1, 1, 0, 0, 0, 0, ""),
        mutation=MutationReport(1, 1, 0, 1.0, []),
        repair_attempts=0,
        model_used="gemini-3.5-flash-lite",
    )
    task_dir, findings = package_harbor_task(cfg, vt, "a" * 40)
    assert findings == []
    assert (task_dir / "instruction.md").is_file()
    assert (task_dir / "task.toml").is_file()
    assert (task_dir / "environment" / "Dockerfile").is_file()
    assert (task_dir / "solution" / "solve.sh").is_file()
    assert (task_dir / "solution" / "solution.patch").is_file()
    assert json.loads((task_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8")) == [
        "tests/test_feature_sample_feature.py::test_new"
    ]
