"""Harbor v0.25.x task packager and static lint validator."""

from __future__ import annotations

import json
from pathlib import Path

from harbor.lint.models import DEFAULT_RULES, LintRule
from harbor.lint.task import lint_task
from harbor.models.task.task import Task

from task_factory.config import FactoryConfig
from task_factory.languages import get_language_profile, to_pascal_case
from task_factory.verifier import VerifiedTask

_EVALUATOR_SCRIPT = '''"""In-container Harbor verifier computing feature + regression rewards."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

APP_DIR = Path("/app")
TESTS_DIR = Path("/tests")
LOGS_DIR = Path("/logs/verifier")


def _parse_junit(xml_path: Path) -> tuple[int, int, int, int, int]:
    if not xml_path.exists():
        return 0, 0, 1, 1, 0
    root = ET.parse(xml_path).getroot()
    suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
    total = sum(int(s.attrib.get("tests", 0)) for s in suites)
    failed = sum(int(s.attrib.get("failures", 0)) for s in suites)
    errors = sum(int(s.attrib.get("errors", 0)) for s in suites)
    skipped = sum(int(s.attrib.get("skipped", 0)) for s in suites)
    passed = max(0, total - failed - errors - skipped)
    return total, passed, failed, errors, skipped


def _run_pytest(args: list[str], xml_path: Path) -> tuple[int, int, int, int, int, int]:
    env = os.environ.copy()
    src_dir = APP_DIR / "src"
    env["PYTHONPATH"] = str(src_dir if src_dir.is_dir() else APP_DIR)
    cmd = [sys.executable, "-m", "pytest", "-q", "--tb=short", f"--junitxml={xml_path}", *args]
    proc = subprocess.run(cmd, cwd=str(APP_DIR), env=env, text=True)
    total, passed, failed, errors, skipped = _parse_junit(xml_path)
    return proc.returncode, total, passed, failed, errors, skipped


def main() -> int:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    cfg_path = TESTS_DIR / "test_config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {"language": "python"}
    language = str(cfg.get("language", "python")).lower()

    if language == "python":
        feature_files = sorted(TESTS_DIR.glob("test_feature_*.py"))
        if not feature_files:
            (LOGS_DIR / "reward.txt").write_text("0.0\\n", encoding="utf-8")
            return 1

        app_tests_dir = APP_DIR / "tests"
        if not app_tests_dir.is_dir():
            app_tests_dir = APP_DIR / "test" if (APP_DIR / "test").is_dir() else APP_DIR
        staged_files: list[Path] = []
        allowed_file = TESTS_DIR / "allowed_failures.json"
        allowed_deselect: list[str] = []
        if allowed_file.is_file():
            allowed_deselect = [f"--deselect={nid}" for nid in json.loads(allowed_file.read_text(encoding="utf-8"))]
        try:
            for src_file in feature_files:
                dest_file = app_tests_dir / src_file.name
                shutil.copy2(src_file, dest_file)
                staged_files.append(dest_file)

            staged_rels = [str(p.relative_to(APP_DIR)) for p in staged_files]
            ignore_args = [f"--ignore={rel}" for rel in staged_rels]
            reg_root = "tests" if (APP_DIR / "tests").is_dir() else ("test" if (APP_DIR / "test").is_dir() else ".")

            feat_rc, f_total, f_passed, f_failed, f_errors, _ = _run_pytest(
                staged_rels,
                LOGS_DIR / "feature_junit.xml",
            )
            reg_rc, r_total, r_passed, r_failed, r_errors, r_skipped = _run_pytest(
                [reg_root, *ignore_args, *allowed_deselect],
                LOGS_DIR / "regression_junit.xml",
            )
        finally:
            for staged in staged_files:
                staged.unlink(missing_ok=True)
    else:
        import re

        fname = str(cfg.get("feature_test_file", ""))
        src_test = TESTS_DIR / fname
        if not fname or not src_test.is_file():
            (LOGS_DIR / "reward.txt").write_text("0.0\\n", encoding="utf-8")
            return 1
        dest_dir = APP_DIR if language == "go" else (APP_DIR / "tests")
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_test = dest_dir / fname
        shutil.copy2(src_test, dest_test)
        try:
            rel_test = str(dest_test.relative_to(APP_DIR))
            if language in {"javascript", "typescript", "web"}:
                cmd = ["node", "--test", "--test-reporter=tap", rel_test]
            elif language == "c":
                cmd = ["sh", "-c", f"gcc -I. -Isrc -Iinclude {rel_test} $(find . -name '*.c' ! -path './tests/*' ! -name '{fname}' -exec grep -L 'main(' {{}} +) -lm -o /tmp/feat_bin && /tmp/feat_bin"]
            elif language == "cpp":
                cmd = ["sh", "-c", f"g++ -std=c++17 -I. -Isrc -Iinclude {rel_test} $(find . \\( -name '*.cpp' -o -name '*.cc' \\) ! -path './tests/*' ! -name '{fname}' -exec grep -L 'main(' {{}} +) -o /tmp/feat_bin && /tmp/feat_bin"]
            elif language == "java":
                cls_name = Path(fname).stem
                cmd = ["sh", "-c", f"mkdir -p /tmp/jcls && javac -d /tmp/jcls $(find . -name '*.java' ! -path './tests/*') {rel_test} && java -cp /tmp/jcls {cls_name}"]
            elif language == "go":
                cmd = ["go", "test", "-v", "./..."]
            elif language == "rust":
                cmd = ["cargo", "test", "--test", Path(fname).stem]
            else:
                cmd = ["sh", "-c", str(cfg.get("test_runner", "true"))]

            proc = subprocess.run(cmd, cwd=str(APP_DIR), capture_output=True, text=True)
            print(proc.stdout)
            print(proc.stderr, file=sys.stderr)
            feat_rc = proc.returncode
            out = proc.stdout + "\\n" + proc.stderr
            passes = re.findall(r"^(?:PASS:|ok\\s+\\d+\\s+-)\\s*(.+)$", out, flags=re.MULTILINE)
            fails = re.findall(r"^(?:FAIL:|not ok\\s+\\d+\\s+-)\\s*(.+)$", out, flags=re.MULTILINE)
            if passes or fails:
                f_passed, f_failed = len(passes), len(fails)
                f_total = f_passed + f_failed
                f_errors = 1 if (feat_rc != 0 and f_failed == 0) else 0
            else:
                f_total, f_passed, f_failed, f_errors = (1, 1, 0, 0) if feat_rc == 0 else (1, 0, 1, 0)
            reg_rc, r_total, r_passed, r_failed, r_errors, r_skipped = (0, 0, 0, 0, 0, 0)
        finally:
            dest_test.unlink(missing_ok=True)

    if r_failed > 0 or r_errors > 0 or (r_total == 0 and reg_rc != 0):
        reward = 0.0
    elif f_total <= 0 or f_errors > 0:
        reward = 0.0
    elif f_passed == f_total:
        reward = 1.0
    else:
        reward = round(f_passed / f_total, 4)

    (LOGS_DIR / "reward.txt").write_text(f"{reward}\\n", encoding="utf-8")
    (LOGS_DIR / "rewards.json").write_text(
        json.dumps(
            {
                "reward": reward,
                "feature_total": f_total,
                "feature_passed": f_passed,
                "feature_failed": f_failed,
                "feature_errors": f_errors,
                "regression_total": r_total,
                "regression_passed": r_passed,
                "regression_failed": r_failed,
                "regression_errors": r_errors,
                "regression_skipped": r_skipped,
                "feature_rc": feat_rc,
                "regression_rc": reg_rc,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        f"Verification summary: reward={reward} "
        f"(feature {f_passed}/{f_total}, regression failed={r_failed} errors={r_errors})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _build_dockerfile(config: FactoryConfig, base_commit: str) -> str:
    clone_url = config.repo_url.rstrip("/")
    if clone_url and not clone_url.endswith(".git"):
        clone_url = f"{clone_url}.git"
    clone_step = (
        f"RUN git clone {clone_url} /app \\\n    && git checkout --detach {base_commit}"
        if clone_url
        else f"WORKDIR /app\n# Local repository baseline commit: {base_commit}"
    )
    sys_pkgs = "git less" if config.language == "python" else "git less python3"
    return (
        f"FROM {config.docker_base_image}\n\n"
        f"RUN apt-get update && apt-get install -y --no-install-recommends {sys_pkgs} \\\n"
        "    && rm -rf /var/lib/apt/lists/*\n\n"
        "WORKDIR /app\n\n"
        f"{clone_step} \\\n"
        f"    && {config.install_command}\n"
    )


def _build_task_toml(config: FactoryConfig, verified: VerifiedTask, base_commit: str) -> str:
    slug = verified.planned.task_slug
    repo_name = config.repo_name
    description = verified.planned.feature_summary.replace('"', '\\"').replace("\n", " ")
    title = verified.planned.title.replace('"', '\\"')
    install_escaped = config.install_command.replace('"', '\\"')
    measured_difficulty = verified.measured_difficulty or verified.planned.difficulty
    keywords = json.dumps([config.language, repo_name, verified.planned.subsystem, "feature-development"])
    extra_meta = [f'language = "{config.language}"', f'generator_model = "{verified.model_used}"']
    if verified.gate_eval is not None:
        if verified.gate_eval.blind_solver_pass_rate is not None:
            extra_meta.append(f"blind_solver_pass_rate = {verified.gate_eval.blind_solver_pass_rate}")
        if verified.gate_eval.blind_solver_model:
            extra_meta.append(f'blind_solver_model = "{verified.gate_eval.blind_solver_model}"')
        if verified.gate_eval.judge_model:
            extra_meta.append(f'judge_model = "{verified.gate_eval.judge_model}"')
    extra_block = "\n".join(extra_meta)
    return (
        'schema_version = "1.4"\n\n'
        "[task]\n"
        f'name = "{config.org_name}/{repo_name}__{slug}"\n'
        f'version = "1.0.0"\n'
        f'description = "{description}"\n'
        f"keywords = {keywords}\n\n"
        "[metadata]\n"
        f'title = "{title}"\n'
        f'repo = "{config.repo_slug}"\n'
        f'repo_url = "{config.repo_url}"\n'
        f'base_commit = "{base_commit}"\n'
        f'license = "{config.repo_license}"\n'
        f'subsystem = "{verified.planned.subsystem}"\n'
        f'difficulty = "{measured_difficulty}"\n'
        f'python_version = "{config.python_version}"\n'
        f'install_command = "{install_escaped}"\n'
        f'test_runner = "{config.test_runner}"\n'
        f"{extra_block}\n"
        'category = "feature_development"\n\n'
        "[verifier]\n"
        "timeout_sec = 300.0\n\n"
        "[agent]\n"
        "timeout_sec = 900.0\n\n"
        "[environment]\n"
        'network_mode = "no-network"\n'
        "build_timeout_sec = 600.0\n"
    )


def package_harbor_task(
    config: FactoryConfig,
    verified: VerifiedTask,
    base_commit: str,
    *,
    allowed_failures: list[str] | None = None,
) -> tuple[Path, list[str]]:
    """Emit a Harbor v0.25.x task folder and validate it with Harbor's Task & lint APIs."""
    slug = verified.planned.task_slug
    task_dir = config.output_dir / f"{config.repo_name}__{slug}"
    env_dir = task_dir / "environment"
    sol_dir = task_dir / "solution"
    tests_dir = task_dir / "tests"

    for d in (env_dir, sol_dir, tests_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1. instruction.md
    (task_dir / "instruction.md").write_text(
        verified.synthesized.instruction_md.rstrip() + "\n",
        encoding="utf-8",
        newline="\n",
    )

    # 2. task.toml
    (task_dir / "task.toml").write_text(
        _build_task_toml(config, verified, base_commit),
        encoding="utf-8",
        newline="\n",
    )

    # 3. environment/Dockerfile
    (env_dir / "Dockerfile").write_text(
        _build_dockerfile(config, base_commit),
        encoding="utf-8",
        newline="\n",
    )

    # 4. solution/solution.patch + solution/solve.sh
    (sol_dir / "solution.patch").write_text(
        verified.solution_patch,
        encoding="utf-8",
        newline="\n",
    )
    (sol_dir / "solve.sh").write_text(
        "#!/bin/bash\nset -euo pipefail\ngit -C /app apply /solution/solution.patch\n",
        encoding="utf-8",
        newline="\n",
    )

    # 5. tests/
    profile = get_language_profile(config.language)
    if config.language == "java":
        feature_filename = f"TestFeature{to_pascal_case(slug)}.java"
    elif config.language == "csharp":
        feature_filename = f"Feature{to_pascal_case(slug)}Tests.cs"
    elif config.language == "php":
        feature_filename = f"Feature{to_pascal_case(slug)}Test.php"
    elif config.language == "go":
        feature_filename = f"feature_{slug}_test.go"
    else:
        feature_filename = f"test_feature_{slug}{profile.feature_test_ext}"

    (tests_dir / feature_filename).write_text(
        verified.synthesized.test_code.rstrip() + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (tests_dir / "test_config.json").write_text(
        json.dumps(
            {
                "language": config.language,
                "test_runner": config.test_runner,
                "feature_test_file": feature_filename,
                "test_paths": config.test_paths,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (tests_dir / "fail_to_pass.json").write_text(
        json.dumps(verified.fail_to_pass, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (tests_dir / "pass_to_pass.json").write_text(
        json.dumps(verified.pass_to_pass, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    if allowed_failures:
        (tests_dir / "allowed_failures.json").write_text(
            json.dumps(allowed_failures, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    (tests_dir / "run_eval.py").write_text(
        _EVALUATOR_SCRIPT,
        encoding="utf-8",
        newline="\n",
    )
    (tests_dir / "test.sh").write_text(
        "#!/bin/bash\nset -u\npython3 /tests/run_eval.py\n",
        encoding="utf-8",
        newline="\n",
    )

    # Validate via Harbor's own Task loader and linter
    if not Task.is_valid_dir(task_dir):
        raise ValueError(f"Harbor Task.is_valid_dir failed for {task_dir}")
    _ = Task(task_dir)

    # Ignore shared-verifier because coding tasks verify the agent's /app modifications in-container.
    selected = DEFAULT_RULES - {LintRule.SHARED_VERIFIER}
    findings = lint_task(task_dir, selected_rules=selected)
    lint_messages = [f"{f.rule.value}: {f.message}" for f in findings]
    if lint_messages:
        raise ValueError(f"Harbor lint errors in {task_dir}: {lint_messages}")

    return task_dir, lint_messages
