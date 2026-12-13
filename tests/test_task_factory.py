"""Unit tests for the Coding Task Factory pipeline components."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from task_factory.cli import build_parser
from task_factory.config import FactoryConfig
from task_factory.packager import _build_dockerfile, package_harbor_task
from task_factory.planner import PlannedTask, TaskPlanBatch, _validate_plan_batch
from task_factory.repo_analyzer import (
    ModuleSummary,
    RepoAnalysis,
    UnsupportedRepositoryError,
    detect_environment,
    validate_github_https_url,
)
from task_factory.synthesizer import FileEdit, SynthesizedTask
from task_factory.verifier import (
    BaselineGateError,
    MutationReport,
    PathEscapeError,
    PytestSummary,
    VerifiedTask,
    _changed_lines_by_file,
    _generate_ast_mutants,
    apply_edits_to_tree,
    compute_reward,
    run_baseline_gate,
    validate_patch_paths,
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
    cfg = FactoryConfig(
        repo_path=tmp_path,
        output_dir=tmp_path / "out",
        repo_slug="acme/widgets",
        repo_url="https://github.com/acme/widgets",
        repo_license="MIT",
        python_version="3.11",
        docker_base_image="python:3.11-slim",
        install_command='pip install --no-cache-dir -e ".[test]"',
    )
    planned = PlannedTask(
        task_slug="sample_feature",
        title="Sample Feature",
        subsystem="types",
        difficulty="easy",
        feature_summary="Adds a new helper.",
        behavior_rules=["Rule A"],
        target_files=["src/widgets/core.py"],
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
        solution_patch="diff --git a/src/widgets/core.py b/src/widgets/core.py\n",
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
    assert task_dir.name == "widgets__sample_feature"
    assert findings == []
    assert (task_dir / "instruction.md").is_file()
    toml_text = (task_dir / "task.toml").read_text(encoding="utf-8")
    assert 'network_mode = "no-network"' in toml_text
    assert 'repo = "acme/widgets"' in toml_text
    assert "click" not in toml_text.lower()
    dockerfile_text = (task_dir / "environment" / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.11-slim" in dockerfile_text
    assert "https://github.com/acme/widgets.git" in dockerfile_text
    assert 'pip install --no-cache-dir -e ".[test]"' in dockerfile_text
    assert (task_dir / "solution" / "solve.sh").is_file()
    assert (task_dir / "solution" / "solution.patch").is_file()
    assert json.loads((task_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8")) == [
        "tests/test_feature_sample_feature.py::test_new"
    ]


def test_validate_github_https_url() -> None:
    canonical, owner, repo = validate_github_https_url("https://github.com/psf/requests.git")
    assert (canonical, owner, repo) == ("https://github.com/psf/requests", "psf", "requests")

    for bad in [
        "http://github.com/psf/requests",
        "git@github.com:psf/requests.git",
        "https://gitlab.com/psf/requests",
        "https://github.com/psf/../requests",
        "https://github.com/psf/requests?token=abc",
        "https://github.com/onlyone",
    ]:
        with pytest.raises(ValueError):
            validate_github_https_url(bad)


def test_detect_environment_empty_and_python(tmp_path: Path) -> None:
    empty_repo = tmp_path / "empty_docs"
    empty_repo.mkdir()
    (empty_repo / "README.md").write_text("# Docs only\n", encoding="utf-8")
    (empty_repo / "package.json").write_text('{"name": "demo"}', encoding="utf-8")
    with pytest.raises(UnsupportedRepositoryError):
        detect_environment(empty_repo)

    py_repo = tmp_path / "py_lib"
    (py_repo / "src" / "mylib").mkdir(parents=True)
    (py_repo / "tests").mkdir()
    (py_repo / "src" / "mylib" / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    (py_repo / "tests" / "test_core.py").write_text("def test_one():\n    assert True\n", encoding="utf-8")
    (py_repo / "pyproject.toml").write_text(
        '[project]\nname = "mylib"\nrequires-python = ">=3.11"\n'
        '[project.optional-dependencies]\ntest = ["pytest"]\n',
        encoding="utf-8",
    )
    env_spec = detect_environment(py_repo)
    assert env_spec.python_version == "3.11"
    assert env_spec.docker_base_image == "python:3.11-slim"
    assert '-e ".[test]"' in env_spec.install_command
    assert env_spec.test_paths == ["tests"]


def test_path_escape_rejection_edits_and_diffs(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "ok.py").write_text("x = 1\n", encoding="utf-8")

    outside_edit = FileEdit(path="../outside.py", search="x", replace="y")
    errs = apply_edits_to_tree(tmp_path, [outside_edit])
    assert errs and ".." in errs[0]

    abs_edit = FileEdit(path="/etc/passwd", search="a", replace="b")
    assert apply_edits_to_tree(tmp_path, [abs_edit])

    bad_patch = (
        "diff --git a/../secret.txt b/../secret.txt\n"
        "--- a/../secret.txt\n"
        "+++ b/../secret.txt\n"
        "@@ -1 +1 @@\n-a\n+b\n"
    )
    with pytest.raises(PathEscapeError):
        validate_patch_paths(tmp_path, bad_patch)


def test_run_baseline_gate_aborts_and_allows_exclusions(tmp_path: Path) -> None:
    repo = tmp_path / "sample_repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "app.py").write_text("def val():\n    return 1\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text(
        "def test_pass():\n    assert True\n\ndef test_known_bad():\n    assert False\n",
        encoding="utf-8",
    )
    (repo / "pyproject.toml").write_text('[project]\nname="sample"\nrequires-python=">=3.12"\n', encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    env_spec = detect_environment(repo)
    with pytest.raises(BaselineGateError):
        run_baseline_gate(repo, sha, Path(sys.executable), env_spec, allow_failures=False)

    allowed, summary = run_baseline_gate(repo, sha, Path(sys.executable), env_spec, allow_failures=True)
    assert len(allowed) == 1
    assert summary.passed == 1
    assert summary.failed == 1


def test_cli_supports_repo_url_and_deprecated_repo_alias() -> None:
    parser = build_parser()
    a1 = parser.parse_args(["generate", "--repo-url", "https://github.com/pallets/click", "--ref", "8.5.1"])
    assert a1.repo_url == "https://github.com/pallets/click"
    assert a1.ref == "8.5.1"

    a2 = parser.parse_args(["analyze", "--repo", "repos/click"])
    assert a2.repo == "repos/click"
    assert _build_dockerfile is not None


def test_detect_environment_python_requirements_without_tests_dir(tmp_path: Path) -> None:
    repo = tmp_path / "app_only"
    repo.mkdir()
    (repo / "app.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")
    (repo / "requirements.txt").write_text("fastapi>=0.110\n", encoding="utf-8")
    env_spec = detect_environment(repo)
    assert env_spec.language == "python"
    assert "-r requirements.txt" in env_spec.install_command
    assert "pytest" in env_spec.install_command
