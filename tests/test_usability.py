"""Tests for Task 3 usability features: doctor, run.py, zip export, and solution runner."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

import run as launcher
from task_factory import web_helpers
from task_factory.doctor import DoctorCheck, print_doctor_report, run_doctor_checks
from task_factory.repo_analyzer import PreparedRepo


def _init_mini_git_repo(repo_dir: Path) -> str:
    """Create a tiny Python + pytest git repository and return its HEAD commit SHA."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "pyproject.toml").write_text(
        '[project]\nname = "mini"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )
    (repo_dir / "mini.py").write_text(
        "def greet(name: str) -> str:\n    return f'hello {name}'\n",
        encoding="utf-8",
    )
    tests_dir = repo_dir / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_mini.py").write_text(
        "from mini import greet\n\ndef test_greet():\n    assert greet('world') == 'hello world'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo_dir), check=True, capture_output=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo_dir), check=True, capture_output=True, text=True
    ).stdout.strip()


def test_doctor_checks_and_missing_git_fix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Doctor checks all 6 prerequisites and reports actionable fixes on missing binaries."""
    checks = run_doctor_checks(tmp_path)
    names = {c.name for c in checks}
    assert names == {
        "Python >= 3.11",
        "GEMINI_API_KEY",
        "Git CLI",
        "Docker Daemon",
        "Network (GitHub HTTPS)",
        "Disk Space",
    }

    orig_which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda cmd: None if cmd == "git" else orig_which(cmd))
    checks_no_git = run_doctor_checks(tmp_path)
    git_chk = next(c for c in checks_no_git if c.name == "Git CLI")
    assert git_chk.status == "FAIL"
    assert "git-scm.com" in git_chk.fix
    rc = print_doctor_report(checks_no_git)
    assert rc == 1

    ok_checks = [DoctorCheck(name="x", status="PASS", detail="ok")]
    assert print_doctor_report(ok_checks) == 0


def test_run_py_help_and_unknown_command() -> None:
    """run.py prints help on --help and exits non-zero on unknown commands."""
    assert launcher.main(["--help"]) == 0
    assert launcher.main(["nonexistent-command"]) == 1


def test_build_task_zip_bytes_contains_harbor_bundle() -> None:
    """Download helper packages task.toml, instruction.md, tests, and solution patch."""
    raw = web_helpers.build_task_zip_bytes("click__choice_case_insensitive_flag")
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        names = set(zf.namelist())
    assert "click__choice_case_insensitive_flag/task.toml" in names
    assert "click__choice_case_insensitive_flag/instruction.md" in names
    assert "click__choice_case_insensitive_flag/solution/solution.patch" in names
    assert "click__choice_case_insensitive_flag/tests/test_feature_choice_case_insensitive_flag.py" in names


def test_estimate_generation_cost_and_time() -> None:
    """Cost/time estimator scales LLM calls with task count and enabled gates."""
    full = web_helpers.estimate_generation_cost_and_time(5, solver_attempts=3, enable_spec_judge=True, enable_blind_solver=True)
    minimal = web_helpers.estimate_generation_cost_and_time(5, solver_attempts=3, enable_spec_judge=False, enable_blind_solver=False)
    assert full["total_llm_calls"] == 1 + 5 * (1 + 1 + 3)
    assert minimal["total_llm_calls"] == 1 + 5
    assert "$" in full["estimated_cost_usd"]
    assert "min" in full["estimated_minutes"]


def test_evaluate_user_submission_isolated_pass_fail_and_escape(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Submit-your-solution runner isolates git worktrees, scores fail_to_pass, and blocks escapes."""
    repo_dir = tmp_path / "mini_repo"
    sha = _init_mini_git_repo(repo_dir)

    tasks_root = tmp_path / "generated_tasks"
    task_dir = tasks_root / "acme__mini" / "mini__shout"
    (task_dir / "tests").mkdir(parents=True)
    (task_dir / "solution").mkdir(parents=True)
    (task_dir / "instruction.md").write_text("Add `shout: bool = False` parameter to `greet`.", encoding="utf-8")
    (task_dir / "task.toml").write_text(
        f'version = "1.0"\n[metadata]\nrepo = "acme/mini"\nrepo_url = "https://github.com/acme/mini"\nbase_commit = "{sha}"\ndifficulty = "easy"\n',
        encoding="utf-8",
    )
    (task_dir / "tests" / "test_feature_shout.py").write_text(
        "from mini import greet\n\ndef test_shout():\n    assert greet('world', shout=True) == 'HELLO WORLD'\n",
        encoding="utf-8",
    )
    (task_dir / "tests" / "fail_to_pass.json").write_text(json.dumps(["tests/test_feature_shout.py::test_shout"]), encoding="utf-8")
    (task_dir / "tests" / "pass_to_pass.json").write_text(json.dumps(["tests/test_mini.py::test_greet"]), encoding="utf-8")

    monkeypatch.setattr(web_helpers, "GENERATED_TASKS_DIR", tasks_root)
    monkeypatch.setattr(
        web_helpers,
        "prepare_repo",
        lambda url, ref=None, workdir=None: PreparedRepo(
            repo_url=url,
            owner="acme",
            name="mini",
            repo_slug="acme/mini",
            repo_path=repo_dir,
            base_commit=sha,
        ),
    )

    good_patch = (
        "diff --git a/mini.py b/mini.py\n"
        "--- a/mini.py\n"
        "+++ b/mini.py\n"
        "@@ -1,2 +1,3 @@\n"
        "-def greet(name: str) -> str:\n"
        "-    return f'hello {name}'\n"
        "+def greet(name: str, shout: bool = False) -> str:\n"
        "+    msg = f'hello {name}'\n"
        "+    return msg.upper() if shout else msg\n"
    )
    res_ok = web_helpers.evaluate_user_submission("mini__shout", patch_text=good_patch)
    assert res_ok["reward"] == 1.0
    assert any(row["Status"] == "PASS" for row in res_ok["per_test"])

    bad_patch = (
        "diff --git a/mini.py b/mini.py\n"
        "--- a/mini.py\n"
        "+++ b/mini.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-def greet(name: str) -> str:\n"
        "+def greet(name: str, shout: bool = False) -> str:\n"
        "     return f'hello {name}'\n"
    )
    res_fail = web_helpers.evaluate_user_submission("mini__shout", patch_text=bad_patch)
    assert res_fail["reward"] == 0.0
    assert any(row["Status"] == "FAIL" for row in res_fail["per_test"])

    escape_patch = (
        "diff --git a/../../../etc/passwd b/../../../etc/passwd\n"
        "--- a/../../../etc/passwd\n"
        "+++ b/../../../etc/passwd\n"
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
    )
    with pytest.raises(ValueError, match="outside|traversal"):
        web_helpers.evaluate_user_submission("mini__shout", patch_text=escape_patch)


def test_multi_repo_web_helpers_aggregation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Multiple repo folders under generated_tasks/ are discovered and aggregated without click assumptions."""
    tasks_root = tmp_path / "generated_tasks"
    for owner_repo, tid in (("acme__alpha", "alpha__feat"), ("beta__gamma", "gamma__feat")):
        tdir = tasks_root / owner_repo / tid
        tdir.mkdir(parents=True)
        (tdir / "task.toml").write_text('version = "1.0"\n', encoding="utf-8")
        (tasks_root / owner_repo / "validation_report.json").write_text(
            json.dumps({"repo": owner_repo.replace("__", "/"), "tasks": [{"task_id": tid, "oracle_reward": 1.0}]}),
            encoding="utf-8",
        )
    monkeypatch.setattr(web_helpers, "GENERATED_TASKS_DIR", tasks_root)
    assert web_helpers.list_generated_repo_folders() == ["acme__alpha", "beta__gamma"]
    metrics = web_helpers.load_all_task_metrics()
    assert set(metrics.keys()) == {"alpha__feat", "gamma__feat"}
    assert web_helpers.load_validation_report("beta__gamma")["repo"] == "beta/gamma"
