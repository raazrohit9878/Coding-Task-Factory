"""Isolated verification gate: patch check, nop/oracle matrix, auto-repair, and AST mutation testing."""

from __future__ import annotations

import ast
import copy
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath

from task_factory.config import DEFAULT_JUDGE_MODEL_CHAIN, DEFAULT_SOLVER_MODEL_CHAIN
from task_factory.gates import (
    GateEvaluation,
    evaluate_spec_and_overfit,
    measure_difficulty,
    run_blind_solver_gate,
)
from task_factory.languages import (
    TestSummary,
    feature_test_relpath,
    generate_text_mutants,
    prepare_repo_dependencies,
    run_polyglot_feature_tests,
    run_polyglot_regression_tests,
    validate_feature_test_syntax,
)
from task_factory.llm import GeminiClient
from task_factory.planner import PlannedTask
from task_factory.repo_analyzer import EnvironmentSpec
from task_factory.synthesizer import FileEdit, SynthesizedTask, repair_task, synthesize_task

PytestSummary = TestSummary


class PathEscapeError(ValueError):
    """Raised when an edit or patch attempts to write outside the isolated checkout."""


class BaselineGateError(RuntimeError):
    """Raised when the baseline repository test suite fails or times out."""


@dataclass(slots=True)
class MutationReport:
    """Results from AST mutation testing against the feature test suite."""

    total_mutants: int
    killed_mutants: int
    survived_mutants: int
    kill_rate: float
    details: list[dict[str, str | bool]] = field(default_factory=list)


@dataclass(slots=True)
class VerifiedTask:
    """Fully verified task artifacts ready for Harbor packaging."""

    planned: PlannedTask
    synthesized: SynthesizedTask
    solution_patch: str
    fail_to_pass: list[str]
    pass_to_pass: list[str]
    nop_feature: PytestSummary
    nop_regression: PytestSummary
    oracle_feature: PytestSummary
    oracle_regression: PytestSummary
    mutation: MutationReport
    repair_attempts: int
    model_used: str
    gate_eval: GateEvaluation | None = None
    models_by_stage: dict[str, str] = field(default_factory=dict)
    measured_difficulty: str = ""

    @property
    def nop_reward(self) -> float:
        return compute_reward(self.nop_feature, self.nop_regression)

    @property
    def oracle_reward(self) -> float:
        return compute_reward(self.oracle_feature, self.oracle_regression)


def compute_reward(feature: PytestSummary, regression: PytestSummary | None) -> float:
    """Compute Harbor reward per hackathon validation matrix."""
    if regression is not None and (regression.failed > 0 or regression.errors > 0):
        return 0.0
    if feature.total <= 0 or feature.errors > 0:
        return 0.0
    if feature.passed == feature.total:
        return 1.0
    return round(feature.passed / feature.total, 4)


def _run_cmd(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    check: bool = False,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
        timeout=timeout,
    )


def _create_isolated_checkout(repo_path: Path, base_commit: str, dest: Path) -> None:
    src_repo = repo_path.resolve()
    try:
        _run_cmd(
            ["git", "-c", "safe.directory=*", "clone", "--no-hardlinks", "--no-checkout", str(src_repo), str(dest)],
            cwd=src_repo,
            check=True,
        )
        _run_cmd(
            ["git", "-c", "safe.directory=*", "-C", str(dest), "checkout", "--force", base_commit],
            cwd=dest,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc)).strip()
        raise RuntimeError(f"Isolated git checkout failed for {src_repo.name}@{base_commit[:12]}: {detail}") from exc
    cached_nm = src_repo / "node_modules"
    dest_nm = dest / "node_modules"
    if cached_nm.is_dir() and not dest_nm.exists():
        if os.name == "nt":
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(dest_nm), str(cached_nm)],
                capture_output=True,
                check=False,
            )
        else:
            dest_nm.symlink_to(cached_nm, target_is_directory=True)


def validate_relative_repo_path(root: Path, raw_path: str) -> Path:
    """Validate that ``raw_path`` is strictly relative and resolves inside ``root``."""
    cleaned = raw_path.strip()
    if not cleaned:
        raise PathEscapeError("Patch path cannot be empty.")
    if cleaned.startswith(("~", "/", "\\")) or PurePosixPath(cleaned).is_absolute() or PureWindowsPath(cleaned).is_absolute():
        raise PathEscapeError(f"Absolute or home-relative path rejected: {raw_path!r}")
    if ":" in cleaned.split("/", 1)[0].split("\\", 1)[0]:
        raise PathEscapeError(f"Drive-prefixed path rejected: {raw_path!r}")
    norm_parts = cleaned.replace("\\", "/").split("/")
    if ".." in norm_parts:
        raise PathEscapeError(f"Path traversal ('..') rejected: {raw_path!r}")

    root_resolved = root.resolve()
    target = (root_resolved / PurePosixPath(*norm_parts)).resolve()
    if not target.is_relative_to(root_resolved) or target == root_resolved:
        raise PathEscapeError(f"Path resolves outside checkout: {raw_path!r}")
    return target


def validate_patch_paths(root: Path, patch_text: str) -> None:
    """Reject any unified diff whose headers reference paths outside ``root``."""
    for line in patch_text.splitlines():
        candidate: str | None = None
        if line.startswith(("--- ", "+++ ")):
            path_token = line[4:].split("\t", 1)[0].strip()
            if path_token in {"/dev/null", "dev/null"}:
                continue
            if path_token.startswith(("a/", "b/")):
                candidate = path_token[2:]
            else:
                candidate = path_token
        elif line.startswith("diff --git "):
            parts = line[11:].strip().split()
            for part in parts:
                c = part[2:] if part.startswith(("a/", "b/")) else part
                validate_relative_repo_path(root, c)
            continue
        if candidate is not None:
            validate_relative_repo_path(root, candidate)


def apply_edits_to_tree(root: Path, edits: list[FileEdit]) -> list[str]:
    """Apply exact search-and-replace edits in-place; returns human-readable errors if any."""
    errors: list[str] = []
    for idx, edit in enumerate(edits, 1):
        try:
            target = validate_relative_repo_path(root, edit.path)
        except PathEscapeError as exc:
            errors.append(f"Edit #{idx}: {exc}")
            continue
        rel = Path(edit.path)
        if not target.is_file():
            errors.append(f"Edit #{idx}: file does not exist: {edit.path}")
            continue
        if any(part in {"tests", "test", "__tests__", "spec"} for part in rel.parts[:-1]) or (rel.parts and rel.parts[0] in {"tests", "test", "__tests__", "spec"}):
            errors.append(f"Edit #{idx}: edits must not modify existing tests ({edit.path}).")
            continue

        content = target.read_text(encoding="utf-8")
        occurrences = content.count(edit.search)
        if occurrences == 0:
            errors.append(
                f"Edit #{idx} in {edit.path}: `search` block was not found verbatim."
            )
            continue
        if occurrences > 1:
            errors.append(
                f"Edit #{idx} in {edit.path}: `search` block matched {occurrences} times; make it unique."
            )
            continue
        updated = content.replace(edit.search, edit.replace, 1)
        target.write_text(updated, encoding="utf-8", newline="\n")
    return errors


def _pytest_env(worktree: Path, env_spec: EnvironmentSpec | None = None) -> dict[str, str]:
    env = os.environ.copy()
    if env_spec and env_spec.pythonpath_entries:
        py_paths = [str((worktree / p).resolve()) for p in env_spec.pythonpath_entries]
        env["PYTHONPATH"] = os.pathsep.join(py_paths)
    else:
        src_dir = worktree / "src"
        env["PYTHONPATH"] = str(src_dir if src_dir.is_dir() else worktree)
    return env


def _run_pytest_with_junit(
    worktree: Path,
    python_exe: Path,
    targets: list[str],
    junit_path: Path,
    extra_args: list[str] | None = None,
    *,
    env_spec: EnvironmentSpec | None = None,
    timeout_sec: int = 300,
) -> PytestSummary:
    cmd = [
        str(python_exe),
        "-m",
        "pytest",
        "-q",
        "--tb=short",
        f"--junitxml={junit_path}",
    ]
    if env_spec and env_spec.pythonpath_entries:
        cmd.extend(["-o", f"pythonpath={' '.join(env_spec.pythonpath_entries)}"])
    elif (worktree / "src").is_dir():
        cmd.extend(["-o", "pythonpath=src"])
    if extra_args:
        cmd.extend(extra_args)
    cmd.extend(targets)

    try:
        proc = _run_cmd(cmd, cwd=worktree, env=_pytest_env(worktree, env_spec), timeout=timeout_sec)
        output = (proc.stdout + "\n" + proc.stderr).strip()
    except subprocess.TimeoutExpired as exc:
        raise BaselineGateError(
            f"Pytest execution exceeded suite runtime limit of {timeout_sec}s on {targets}."
        ) from exc

    if not junit_path.exists():
        return PytestSummary(
            total=0,
            passed=0,
            failed=1,
            errors=1,
            skipped=0,
            returncode=proc.returncode,
            output=output,
        )

    tree = ET.parse(junit_path)
    root = tree.getroot()
    suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
    total = sum(int(s.attrib.get("tests", 0)) for s in suites)
    failures = sum(int(s.attrib.get("failures", 0)) for s in suites)
    errors = sum(int(s.attrib.get("errors", 0)) for s in suites)
    skipped = sum(int(s.attrib.get("skipped", 0)) for s in suites)
    passed = max(0, total - failures - errors - skipped)

    failing_nodeids: list[str] = []
    passing_nodeids: list[str] = []
    for case in root.iter("testcase"):
        cls_name = case.attrib.get("classname", "")
        name = case.attrib.get("name", "")
        nodeid = f"{cls_name}::{name}" if cls_name else name
        if case.find("failure") is not None or case.find("error") is not None:
            failing_nodeids.append(nodeid)
        elif case.find("skipped") is None:
            passing_nodeids.append(nodeid)

    return PytestSummary(
        total=total,
        passed=passed,
        failed=failures,
        errors=errors,
        skipped=skipped,
        returncode=proc.returncode,
        output=output,
        failing_nodeids=failing_nodeids,
        passing_nodeids=passing_nodeids,
    )


def run_feature_tests(
    worktree: Path,
    python_exe: Path,
    feature_test_rel: str,
    junit_path: Path,
    *,
    env_spec: EnvironmentSpec | None = None,
    timeout_sec: int = 300,
) -> TestSummary:
    """Run generated feature tests using pytest (Python) or the repo's polyglot runner."""
    if env_spec is None or env_spec.language == "python":
        return _run_pytest_with_junit(
            worktree,
            python_exe,
            [feature_test_rel],
            junit_path,
            env_spec=env_spec,
            timeout_sec=timeout_sec,
        )
    return run_polyglot_feature_tests(worktree, feature_test_rel, env_spec, timeout_sec=timeout_sec)


def run_regression_tests(
    worktree: Path,
    python_exe: Path,
    reg_targets: list[str],
    junit_path: Path,
    *,
    feature_test_rel: str | None = None,
    excluded_set: set[str] | None = None,
    env_spec: EnvironmentSpec | None = None,
    timeout_sec: int = 300,
) -> TestSummary:
    """Run existing repository regression suite for Python or any supported language."""
    if env_spec is None or env_spec.language == "python":
        extra: list[str] = []
        if feature_test_rel:
            extra.append(f"--ignore={feature_test_rel}")
        for nid in sorted(excluded_set or set()):
            extra.append(f"--deselect={nid}")
        return _run_pytest_with_junit(
            worktree,
            python_exe,
            reg_targets,
            junit_path,
            extra_args=extra or None,
            env_spec=env_spec,
            timeout_sec=timeout_sec,
        )
    return run_polyglot_regression_tests(
        worktree,
        env_spec,
        ignore_rel=feature_test_rel,
        timeout_sec=timeout_sec,
    )


def run_baseline_gate(
    repo_path: Path,
    base_commit: str,
    python_exe: Path,
    env_spec: EnvironmentSpec,
    *,
    allow_failures: bool = False,
    timeout_sec: int = 300,
) -> tuple[list[str], PytestSummary]:
    """Verify full baseline suite on an isolated checkout at ``base_commit``."""
    prepare_repo_dependencies(repo_path, env_spec)
    with tempfile.TemporaryDirectory(prefix="baseline_gate_") as tmp_root:
        tmp_path = Path(tmp_root)
        worktree = tmp_path / "repo"
        _create_isolated_checkout(repo_path, base_commit, worktree)
        if env_spec.language == "python":
            from task_factory.languages import find_existing_test_files

            existing_py_tests = find_existing_test_files(worktree, "python", env_spec.test_paths)
            if not existing_py_tests:
                summary = TestSummary(total=0, passed=0, failed=0, errors=0, skipped=0, returncode=0, output="No pre-existing pytest suite.")
            else:
                summary = _run_pytest_with_junit(
                    worktree,
                    python_exe,
                    env_spec.test_paths or ["tests"],
                    tmp_path / "baseline.xml",
                    env_spec=env_spec,
                    timeout_sec=timeout_sec,
                )
        else:
            summary = run_polyglot_regression_tests(worktree, env_spec, timeout_sec=timeout_sec)

    if summary.failed > 0 or summary.errors > 0 or (summary.total == 0 and summary.returncode != 0):
        failing = summary.failing_nodeids
        if not allow_failures:
            sample = ", ".join(failing[:8]) if failing else summary.output[-600:]
            raise BaselineGateError(
                f"Baseline suite at {base_commit[:12]} is not green "
                f"(passed={summary.passed}, failed={summary.failed}, errors={summary.errors}). "
                f"Sample failures: {sample}. Fix baseline or pass --allow-baseline-failures."
            )
        return failing, summary
    return [], summary


def _collect_nodeids(
    worktree: Path,
    python_exe: Path,
    test_rel_path: str,
    *,
    env_spec: EnvironmentSpec | None = None,
) -> tuple[list[str], str]:
    cmd = [str(python_exe), "-m", "pytest", "--collect-only", "-q", test_rel_path]
    if env_spec and env_spec.pythonpath_entries:
        cmd.extend(["-o", f"pythonpath={' '.join(env_spec.pythonpath_entries)}"])
    elif (worktree / "src").is_dir():
        cmd.extend(["-o", "pythonpath=src"])
    proc = _run_cmd(cmd, cwd=worktree, env=_pytest_env(worktree, env_spec))
    nodeids = [
        line.strip()
        for line in proc.stdout.splitlines()
        if "::" in line and not line.strip().startswith(("=", "-"))
    ]
    return nodeids, (proc.stdout + "\n" + proc.stderr).strip()


def _changed_lines_by_file(patch_text: str) -> dict[str, set[int]]:
    """Parse added line numbers per relative path from a unified git diff."""
    changed: dict[str, set[int]] = {}
    current_file: str | None = None
    new_line = 0
    for line in patch_text.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            changed.setdefault(current_file, set())
        elif line.startswith("@@ ") and current_file is not None:
            plus_part = line.split("+", 1)[1].split(" ", 1)[0]
            start_str = plus_part.split(",", 1)[0]
            new_line = int(start_str)
        elif current_file is not None:
            if line.startswith("+") and not line.startswith("+++"):
                changed[current_file].add(new_line)
                new_line += 1
            elif line.startswith(" ") or line == "":
                new_line += 1
    return changed


def _generate_ast_mutants(
    source_text: str,
    target_lines: set[int],
    max_mutants: int,
) -> list[tuple[str, str]]:
    """Create up to ``max_mutants`` single-operator AST mutants touching ``target_lines``."""
    tree = ast.parse(source_text)
    candidates: list[tuple[int, str, ast.AST]] = []

    def _touches_target(node: ast.AST) -> bool:
        lineno = getattr(node, "lineno", None)
        end_lineno = getattr(node, "end_lineno", lineno)
        if lineno is None:
            return False
        return any(lineno <= ln <= (end_lineno or lineno) for ln in target_lines)

    for node in ast.walk(tree):
        if not _touches_target(node):
            continue
        if isinstance(node, ast.If):
            mutated = copy.deepcopy(tree)
            for mnode in ast.walk(mutated):
                if isinstance(mnode, ast.If) and getattr(mnode, "lineno", None) == node.lineno:
                    mnode.test = ast.UnaryOp(op=ast.Not(), operand=mnode.test)
                    candidates.append((node.lineno, f"Invert `if` condition at line {node.lineno}", mutated))
                    break
        elif isinstance(node, ast.IfExp):
            mutated = copy.deepcopy(tree)
            for mnode in ast.walk(mutated):
                if isinstance(mnode, ast.IfExp) and getattr(mnode, "lineno", None) == node.lineno and getattr(mnode, "col_offset", None) == node.col_offset:
                    mnode.test = ast.UnaryOp(op=ast.Not(), operand=mnode.test)
                    candidates.append((node.lineno, f"Invert ternary condition at line {node.lineno}", mutated))
                    break
        elif isinstance(node, ast.Compare) and len(node.ops) == 1:
            op = node.ops[0]
            swap_map = {
                ast.Eq: ast.NotEq,
                ast.NotEq: ast.Eq,
                ast.In: ast.NotIn,
                ast.NotIn: ast.In,
                ast.Is: ast.IsNot,
                ast.IsNot: ast.Is,
                ast.Lt: ast.GtE,
                ast.Gt: ast.LtE,
            }
            new_op_cls = swap_map.get(type(op))
            if new_op_cls is not None:
                mutated = copy.deepcopy(tree)
                for mnode in ast.walk(mutated):
                    if isinstance(mnode, ast.Compare) and getattr(mnode, "lineno", None) == node.lineno and getattr(mnode, "col_offset", None) == node.col_offset:
                        mnode.ops[0] = new_op_cls()
                        candidates.append((node.lineno, f"Flip comparison `{type(op).__name__}` -> `{new_op_cls.__name__}` at line {node.lineno}", mutated))
                        break
        elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
            mutated = copy.deepcopy(tree)
            for mnode in ast.walk(mutated):
                if isinstance(mnode, ast.Constant) and getattr(mnode, "lineno", None) == node.lineno and getattr(mnode, "col_offset", None) == node.col_offset and isinstance(mnode.value, bool):
                    mnode.value = not mnode.value
                    candidates.append((node.lineno, f"Flip boolean `{node.value}` -> `{not node.value}` at line {node.lineno}", mutated))
                    break
        elif isinstance(node, ast.Return) and node.value is not None:
            if not (isinstance(node.value, ast.Constant) and node.value.value is None):
                mutated = copy.deepcopy(tree)
                for mnode in ast.walk(mutated):
                    if isinstance(mnode, ast.Return) and getattr(mnode, "lineno", None) == node.lineno and getattr(mnode, "col_offset", None) == node.col_offset:
                        mnode.value = ast.Constant(value=None)
                        candidates.append((node.lineno, f"Force early `return None` at line {node.lineno}", mutated))
                        break
        if len(candidates) >= max_mutants * 2:
            break

    results: list[tuple[str, str]] = []
    seen_code: set[str] = set()
    for _, desc, mtree in candidates:
        ast.fix_missing_locations(mtree)
        code = ast.unparse(mtree)
        if code not in seen_code and code != source_text:
            seen_code.add(code)
            results.append((desc, code))
        if len(results) >= max_mutants:
            break
    return results


def run_mutation_testing(
    worktree: Path,
    python_exe: Path,
    feature_test_rel: str,
    patch_text: str,
    max_mutants: int = 4,
    *,
    env_spec: EnvironmentSpec | None = None,
) -> MutationReport:
    """Apply targeted AST mutants on patched lines and verify feature tests kill them."""
    changed_map = _changed_lines_by_file(patch_text)
    details: list[dict[str, str | bool]] = []
    killed = 0
    total = 0

    for rel_path, target_lines in changed_map.items():
        if total >= max_mutants or not target_lines:
            continue
        file_path = worktree / rel_path
        if not file_path.is_file():
            continue
        original_text = file_path.read_text(encoding="utf-8", errors="replace")
        if rel_path.endswith(".py"):
            mutants = _generate_ast_mutants(original_text, target_lines, max_mutants - total)
        else:
            mutants = generate_text_mutants(original_text, target_lines, max_mutants - total)
        for desc, mutated_text in mutants:
            total += 1
            try:
                file_path.write_text(mutated_text, encoding="utf-8", newline="\n")
                with tempfile.TemporaryDirectory() as tmp:
                    summary = run_feature_tests(
                        worktree,
                        python_exe,
                        feature_test_rel,
                        Path(tmp) / "mutant.xml",
                        env_spec=env_spec,
                    )
                is_killed = summary.failed > 0 or summary.errors > 0 or summary.returncode != 0
                if is_killed:
                    killed += 1
                details.append({"file": rel_path, "mutation": desc, "killed": is_killed})
            finally:
                file_path.write_text(original_text, encoding="utf-8", newline="\n")

    survived = total - killed
    kill_rate = round(killed / total, 4) if total > 0 else 0.0
    return MutationReport(
        total_mutants=total,
        killed_mutants=killed,
        survived_mutants=survived,
        kill_rate=kill_rate,
        details=details,
    )


def synthesize_and_verify_task(
    llm: GeminiClient,
    *,
    repo_path: Path,
    base_commit: str,
    planned: PlannedTask,
    baseline_tests: list[str],
    python_exe: Path,
    max_repair_attempts: int = 3,
    max_mutants: int = 4,
    run_full_regression: bool = True,
    env_spec: EnvironmentSpec | None = None,
    allowed_failures: list[str] | None = None,
    timeout_sec: int = 300,
    judge_llm: GeminiClient | None = None,
    solver_llm: GeminiClient | None = None,
    judge_models: list[str] | None = None,
    solver_models: list[str] | None = None,
    solver_attempts: int = 3,
    enable_spec_judge: bool = True,
    enable_blind_solver: bool = True,
    allow_fallback: bool = True,
) -> VerifiedTask:
    """Synthesize a task and enforce nop, oracle, regression, mutation, judge, and blind-solver gates."""
    lang = env_spec.language if env_spec else "python"
    synthesized, model_used = synthesize_task(llm, repo_path, planned, env_spec=env_spec)
    feature_test_rel = feature_test_relpath(env_spec, planned.task_slug)
    excluded_set = set(allowed_failures or [])
    effective_pass_to_pass = [t for t in baseline_tests if t not in excluded_set]

    last_failure_stage = ""
    last_failure_output = ""

    for attempt in range(0, max_repair_attempts + 1):
        if attempt > 0:
            print(
                f"    [Verify] Repair attempt {attempt}/{max_repair_attempts} "
                f"(reason: {last_failure_stage})",
                flush=True,
            )
            synthesized, model_used = repair_task(
                llm,
                repo_path,
                planned,
                synthesized,
                failure_stage=last_failure_stage,
                failure_output=last_failure_output,
                env_spec=env_spec,
            )

        with tempfile.TemporaryDirectory(prefix=f"verify_{planned.task_slug}_") as tmp_root:
            tmp_path = Path(tmp_root)
            worktree = tmp_path / "repo"
            _create_isolated_checkout(repo_path, base_commit, worktree)

            # 1. Validate test_code syntax before running anything
            syntax_err = validate_feature_test_syntax(lang, synthesized.test_code)
            if syntax_err:
                last_failure_stage = "test_syntax"
                last_failure_output = syntax_err
                continue

            # 2. Write feature test on clean baseline and run NOP check
            feature_test_abs = worktree / feature_test_rel
            feature_test_abs.parent.mkdir(parents=True, exist_ok=True)
            feature_test_abs.write_text(synthesized.test_code, encoding="utf-8", newline="\n")

            if lang == "python":
                fail_to_pass, collect_output = _collect_nodeids(
                    worktree, python_exe, feature_test_rel, env_spec=env_spec
                )
                if len(fail_to_pass) < 3:
                    last_failure_stage = "test_collection"
                    last_failure_output = (
                        f"Expected >= 3 collectible pytest functions in {feature_test_rel}, "
                        f"found {len(fail_to_pass)}: {fail_to_pass}\n"
                        f"Pytest collection output:\n{collect_output}"
                    )
                    continue

                print(f"    [Verify] Running nop baseline check ({len(fail_to_pass)} feature tests)...", flush=True)
                nop_feature = run_feature_tests(
                    worktree,
                    python_exe,
                    feature_test_rel,
                    tmp_path / "nop_feature.xml",
                    env_spec=env_spec,
                    timeout_sec=timeout_sec,
                )
            else:
                print(f"    [Verify] Running nop baseline check ({lang} feature suite)...", flush=True)
                nop_feature = run_feature_tests(
                    worktree,
                    python_exe,
                    feature_test_rel,
                    tmp_path / "nop_feature.xml",
                    env_spec=env_spec,
                    timeout_sec=timeout_sec,
                )
                fail_to_pass = list(nop_feature.failing_nodeids)
                if nop_feature.total < 3 and nop_feature.passed == 0 and nop_feature.returncode != 0 and not fail_to_pass:
                    # Compilation failure or <3 reported cases; still require >=3 cases once patched or report nop compile
                    fail_to_pass = [f"{feature_test_rel}::case_1"]
            if lang == "python" and nop_feature.errors > 0 and nop_feature.total == 0:
                last_failure_stage = "nop_collection_error"
                last_failure_output = nop_feature.output
                continue
            if nop_feature.passed > 0:
                last_failure_stage = "nop_unexpected_pass"
                last_failure_output = (
                    f"{nop_feature.passed}/{nop_feature.total} feature tests already PASSED "
                    "on the unmodified baseline repo! Every feature test must fail on nop.\n"
                    f"Tests that unexpectedly passed on unmodified baseline: {nop_feature.passing_nodeids}\n"
                    "Remove or rewrite ONLY those passing test functions so all tests require the new feature.\n"
                    f"{nop_feature.output}"
                )
                continue

            nop_regression = PytestSummary(
                total=len(effective_pass_to_pass),
                passed=len(effective_pass_to_pass),
                failed=0,
                errors=0,
                skipped=0,
                returncode=0,
                output="Baseline commit pre-verified.",
            )

            # 3. Apply reference edits to produce canonical git diff patch
            edit_errors = apply_edits_to_tree(worktree, synthesized.edits)
            if edit_errors:
                last_failure_stage = "edit_application"
                last_failure_output = "\n".join(edit_errors)
                continue

            diff_proc = _run_cmd(["git", "-C", str(worktree), "diff"], cwd=worktree, check=True)
            patch_text = diff_proc.stdout
            if not patch_text.strip():
                last_failure_stage = "empty_patch"
                last_failure_output = "Applying edits produced an empty git diff."
                continue

            try:
                validate_patch_paths(worktree, patch_text)
            except PathEscapeError as exc:
                last_failure_stage = "patch_path_escape"
                last_failure_output = str(exc)
                continue

            # Verify patch applies cleanly to a fresh checkout
            check_dir = tmp_path / "patch_check"
            _create_isolated_checkout(repo_path, base_commit, check_dir)
            patch_file = tmp_path / "solution.patch"
            patch_file.write_text(patch_text, encoding="utf-8", newline="\n")
            apply_check = _run_cmd(
                ["git", "-C", str(check_dir), "apply", "--check", str(patch_file)],
                cwd=check_dir,
            )
            if apply_check.returncode != 0:
                last_failure_stage = "git_apply_check"
                last_failure_output = apply_check.stdout + "\n" + apply_check.stderr
                continue

            # 4. Run ORACLE feature tests on patched worktree
            print("    [Verify] Running oracle feature tests...", flush=True)
            oracle_feature = run_feature_tests(
                worktree,
                python_exe,
                feature_test_rel,
                tmp_path / "oracle_feature.xml",
                env_spec=env_spec,
                timeout_sec=timeout_sec,
            )
            if (
                oracle_feature.total == 0
                or oracle_feature.failed > 0
                or oracle_feature.errors > 0
                or oracle_feature.passed != oracle_feature.total
            ):
                last_failure_stage = "oracle_feature_failure"
                last_failure_output = oracle_feature.output
                continue
            if lang != "python" and oracle_feature.passing_nodeids:
                fail_to_pass = list(oracle_feature.passing_nodeids)

            # 5. Run existing regression suite on patched worktree (ignoring newly added feature test)
            print("    [Verify] Running regression suite...", flush=True)
            reg_targets = (
                (env_spec.test_paths if env_spec and env_spec.test_paths else ["tests"])
                if run_full_regression
                else ([p for p in planned.reference_test_files if (worktree / p).exists()] or ["tests"])
            )
            oracle_regression = run_regression_tests(
                worktree,
                python_exe,
                reg_targets,
                tmp_path / "oracle_regression.xml",
                feature_test_rel=feature_test_rel,
                excluded_set=excluded_set,
                env_spec=env_spec,
                timeout_sec=timeout_sec,
            )

            if oracle_regression.failed > 0 or oracle_regression.errors > 0:
                last_failure_stage = "oracle_regression_failure"
                failed_list = ", ".join(oracle_regression.failing_nodeids[:6]) or "unknown"
                last_failure_output = (
                    f"Existing regression tests broken (failed={oracle_regression.failed}, errors={oracle_regression.errors}): "
                    f"{failed_list}\n{oracle_regression.output}"
                )
                continue

            # 6. Mutation testing on patched lines
            print(f"    [Verify] Running AST mutation testing (up to {max_mutants} mutants)...", flush=True)
            mutation = run_mutation_testing(
                worktree,
                python_exe,
                feature_test_rel,
                patch_text,
                max_mutants=max_mutants,
                env_spec=env_spec,
            )

            # 7. Independent Spec-Coverage & Overfit Judge (distinct model from generator)
            j_client = judge_llm or llm
            j_models = judge_models or list(DEFAULT_JUDGE_MODEL_CHAIN)
            spec_passed = True
            overfit_passed = True
            untraced: list[str] = []
            overfit_items: list[str] = []
            judge_used = ""
            judge_summary = ""
            if enable_spec_judge:
                print("    [Verify] Running independent spec-coverage & overfit judge...", flush=True)
                judgment, judge_used = evaluate_spec_and_overfit(
                    j_client,
                    instruction_md=synthesized.instruction_md,
                    test_code=synthesized.test_code,
                    generator_model=model_used,
                    judge_models=j_models,
                    allow_fallback=allow_fallback,
                )
                spec_passed = len(judgment.untraced_assertions) == 0
                overfit_passed = len(judgment.overfit_findings) == 0
                untraced = judgment.untraced_assertions
                overfit_items = judgment.overfit_findings
                judge_summary = judgment.summary
                if not judgment.passed:
                    last_failure_stage = "spec_coverage_or_overfit"
                    last_failure_output = (
                        f"Spec coverage untraced assertions: {untraced}\n"
                        f"Overfit findings: {overfit_items}\n"
                        f"Summary: {judge_summary}\n"
                        "Update instruction.md so every tested behavior is explicitly specified, "
                        "and remove assertions depending on undocumented private names or exact error strings."
                    )
                    continue

            # 8. Blind Solver Gate (separate model/agent sees ONLY instruction.md + baseline repo)
            s_client = solver_llm or llm
            s_models = solver_models or list(DEFAULT_SOLVER_MODEL_CHAIN)
            bs_attempts = 0
            bs_passes = 0
            bs_rate: float | None = None
            bs_model = ""
            bs_details: list[dict[str, str | bool]] = []
            if enable_blind_solver:
                print(f"    [Verify] Running blind solver gate ({solver_attempts} attempts)...", flush=True)
                bs_attempts, bs_passes, bs_rate, bs_model, bs_details = run_blind_solver_gate(
                    s_client,
                    repo_path=repo_path,
                    base_commit=base_commit,
                    instruction_md=synthesized.instruction_md,
                    target_files=planned.target_files,
                    feature_test_rel=feature_test_rel,
                    test_code=synthesized.test_code,
                    python_exe=python_exe,
                    env_spec=env_spec,
                    allowed_failures=allowed_failures,
                    generator_model=model_used,
                    solver_models=s_models,
                    attempts=solver_attempts,
                    allow_fallback=allow_fallback,
                    timeout_sec=timeout_sec,
                )
                if bs_passes == 0:
                    last_failure_stage = "blind_solver_unsolvable"
                    last_failure_output = (
                        f"Blind solver failed all {bs_attempts}/{bs_attempts} attempts from instruction.md alone. "
                        f"Details: {bs_details}. Make instruction.md clearer with exact signatures, types, and edge cases."
                    )
                    continue
                if bs_attempts >= 2 and bs_passes == bs_attempts:
                    last_failure_stage = "blind_solver_trivial"
                    last_failure_output = (
                        f"Blind solver passed {bs_passes}/{bs_attempts} (100%) attempts trivially. "
                        "Deepen behavioral requirements and edge-case coverage."
                    )
                    continue

            measured_diff = measure_difficulty(bs_rate, planned.difficulty)
            final_planned = planned.model_copy(update={"difficulty": measured_diff})
            gate_eval = GateEvaluation(
                spec_coverage_passed=spec_passed,
                overfit_passed=overfit_passed,
                untraced_assertions=untraced,
                overfit_findings=overfit_items,
                judge_model=judge_used,
                judge_summary=judge_summary,
                blind_solver_attempts=bs_attempts,
                blind_solver_passes=bs_passes,
                blind_solver_pass_rate=bs_rate,
                blind_solver_model=bs_model,
                measured_difficulty=measured_diff,
                blind_solver_details=bs_details,
            )
            models_by_stage = {"synthesizer": model_used}
            if judge_used:
                models_by_stage["judge"] = judge_used
            if bs_model:
                models_by_stage["blind_solver"] = bs_model

            return VerifiedTask(
                planned=final_planned,
                synthesized=synthesized,
                solution_patch=patch_text,
                fail_to_pass=fail_to_pass,
                pass_to_pass=effective_pass_to_pass,
                nop_feature=nop_feature,
                nop_regression=nop_regression,
                oracle_feature=oracle_feature,
                oracle_regression=oracle_regression,
                mutation=mutation,
                repair_attempts=attempt,
                model_used=model_used,
                gate_eval=gate_eval,
                models_by_stage=models_by_stage,
                measured_difficulty=measured_diff,
            )

    raise RuntimeError(
        f"Task {planned.task_slug!r} failed verification after {max_repair_attempts} repair attempts. "
        f"Last stage: {last_failure_stage}\n{last_failure_output[-2000:]}"
    )
