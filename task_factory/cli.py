"""Command-line interface for the Coding Task Factory pipeline."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from rich.console import Console
from rich.table import Table

from task_factory.config import (
    DEFAULT_JUDGE_MODEL_CHAIN,
    DEFAULT_MAX_BASELINE_RUNTIME_SEC,
    DEFAULT_MAX_REPO_MB,
    DEFAULT_MODEL_CHAIN,
    DEFAULT_SOLVER_MODEL_CHAIN,
    FactoryConfig,
)
from task_factory.doctor import print_doctor_report, run_doctor_checks
from task_factory.llm import GeminiClient, LLMGenerationError
from task_factory.packager import package_harbor_task
from task_factory.planner import PlannedTask, plan_feature_tasks
from task_factory.repo_analyzer import (
    PreparedRepo,
    RepoAnalysis,
    UnsupportedRepositoryError,
    analyze_repository,
    detect_environment,
    prepare_repo,
)
from task_factory.reporter import write_run_manifest, write_validation_reports
from task_factory.verifier import (
    BaselineGateError,
    PathEscapeError,
    VerifiedTask,
    _collect_nodeids,
    _create_isolated_checkout,
    _run_cmd,
    compute_reward,
    run_baseline_gate,
    run_feature_tests,
    run_regression_tests,
    synthesize_and_verify_task,
)

console = Console()


def _resolve_python(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    return Path(sys.executable).resolve()


def _resolve_repo_target(args: argparse.Namespace) -> tuple[Path, str | None, str, str, str, Path]:
    """Resolve repository input from ``--repo-url`` or deprecated ``--repo``."""
    repo_url_arg = getattr(args, "repo_url", None)
    repo_path_arg = getattr(args, "repo", None)
    ref_arg = getattr(args, "ref", None) or getattr(args, "base_commit", None)
    workdir = Path(getattr(args, "workdir", "workdir"))
    max_repo_mb = int(getattr(args, "max_repo_mb", DEFAULT_MAX_REPO_MB))
    base_output = Path(getattr(args, "output_dir", "generated_tasks"))

    if repo_url_arg:
        prepared: PreparedRepo = prepare_repo(
            repo_url_arg,
            ref_arg,
            workdir=workdir,
            max_repo_mb=max_repo_mb,
        )
        out_dir = (
            base_output / f"{prepared.owner}__{prepared.name}"
            if str(base_output).replace("\\", "/").rstrip("/") == "generated_tasks"
            else base_output
        )
        return (
            prepared.repo_path,
            prepared.base_commit,
            prepared.repo_slug,
            prepared.repo_url,
            prepared.name,
            out_dir.resolve(),
        )

    if repo_path_arg:
        console.print(
            "[yellow]DEPRECATED: --repo <path> is deprecated; use --repo-url <https://github.com/owner/name> [--ref <tag|sha>].[/yellow]"
        )
        local_path = Path(repo_path_arg).resolve()
        if ref_arg:
            subprocess.run(
                ["git", "-C", str(local_path), "checkout", "--force", ref_arg],
                check=True,
                capture_output=True,
                text=True,
            )
        return (
            local_path,
            ref_arg,
            getattr(args, "repo_slug", None) or "",
            "",
            local_path.name,
            base_output.resolve(),
        )

    raise ValueError("Provide --repo-url <https://github.com/owner/name> (or deprecated --repo <path>).")


def cmd_doctor(args: argparse.Namespace) -> int:
    checks = run_doctor_checks()
    rc = print_doctor_report(checks, console)
    if args.strict and any(c.status != "PASS" for c in checks):
        return 1
    return rc


def cmd_analyze(args: argparse.Namespace) -> int:
    py_exe = _resolve_python(args.python)
    repo_path, base_commit, repo_slug, repo_url, _, _ = _resolve_repo_target(args)
    analysis = analyze_repository(
        repo_path,
        base_commit=base_commit,
        repo_slug=repo_slug or None,
        repo_url=repo_url or None,
        python_exe=py_exe,
        max_repo_mb=args.max_repo_mb,
    )
    console.print(analysis.to_prompt_context())
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    started_at = datetime.now(UTC).isoformat()
    py_exe = _resolve_python(args.python)
    repo_path, resolved_commit, repo_slug, repo_url, repo_name, output_dir = _resolve_repo_target(args)
    models = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else list(DEFAULT_MODEL_CHAIN)
    solver_models = (
        [m.strip() for m in args.solver_models.split(",") if m.strip()]
        if getattr(args, "solver_models", None)
        else list(DEFAULT_SOLVER_MODEL_CHAIN)
    )
    judge_models = (
        [m.strip() for m in args.judge_models.split(",") if m.strip()]
        if getattr(args, "judge_models", None)
        else list(DEFAULT_JUDGE_MODEL_CHAIN)
    )

    console.rule("[bold blue]Step 1: Repository & Environment Analysis")
    analysis: RepoAnalysis = analyze_repository(
        repo_path,
        base_commit=resolved_commit,
        repo_slug=repo_slug or None,
        repo_url=repo_url or None,
        python_exe=py_exe,
        max_repo_mb=args.max_repo_mb,
    )
    cfg = FactoryConfig(
        repo_path=analysis.repo_path,
        output_dir=output_dir,
        base_commit=analysis.base_commit,
        repo_slug=analysis.repo_slug,
        repo_url=analysis.repo_url,
        repo_license=analysis.license_name,
        num_tasks=args.num_tasks,
        max_repair_attempts=args.max_repairs,
        max_mutants_per_task=args.max_mutants,
        model_chain=models,
        solver_model_chain=solver_models,
        judge_model_chain=judge_models,
        solver_attempts=args.solver_attempts,
        enable_blind_solver=not args.skip_blind_solver,
        enable_spec_judge=not args.skip_spec_judge,
        pinned_model=args.pin_model,
        allow_fallback=not args.no_fallback,
        run_full_regression_during_verify=not args.fast_regression,
        python_executable=py_exe,
        language=analysis.environment.language,
        python_version=analysis.environment.python_version,
        docker_base_image=analysis.environment.docker_base_image,
        install_command=analysis.environment.install_command,
        test_runner=analysis.environment.test_runner,
        test_paths=list(analysis.environment.test_paths),
        allow_baseline_failures=args.allow_baseline_failures,
        max_repo_mb=args.max_repo_mb,
        max_baseline_runtime_sec=args.max_suite_runtime,
    )
    console.print(
        f"Analyzed [bold]{analysis.repo_slug}[/bold] @ [cyan]{analysis.base_commit}[/cyan] "
        f"({cfg.language}, Docker={cfg.docker_base_image}, {len(analysis.modules)} modules, {len(analysis.collected_tests)} tests)"
    )

    console.rule("[bold blue]Step 1b: Baseline Suite Gate (Isolated Checkout)")
    allowed_failures, baseline_summary = run_baseline_gate(
        cfg.repo_path,
        analysis.base_commit,
        py_exe,
        analysis.environment,
        allow_failures=cfg.allow_baseline_failures,
        timeout_sec=cfg.max_baseline_runtime_sec,
    )
    analysis.allowed_failures = allowed_failures
    console.print(
        f"Baseline suite passed={baseline_summary.passed}, failed={baseline_summary.failed}, "
        f"skipped={baseline_summary.skipped} (excluded={len(allowed_failures)})"
    )

    llm = GeminiClient(
        cfg.model_chain,
        pinned_model=cfg.pinned_model,
        allow_fallback=cfg.allow_fallback,
    )
    solver_llm = GeminiClient(cfg.solver_model_chain, allow_fallback=cfg.allow_fallback)
    judge_llm = GeminiClient(cfg.judge_model_chain, allow_fallback=cfg.allow_fallback)
    prefix = f"{cfg.repo_name}__"

    if cfg.output_dir.exists() and args.clean:
        for child in cfg.output_dir.iterdir():
            if child.is_dir() and child.name.startswith(prefix):
                shutil.rmtree(child)

    console.rule("[bold blue]Step 2: Planning Diverse Feature Tasks")
    verified_tasks: list[VerifiedTask] = []
    task_dirs: list[Path] = []
    used_slugs: set[str] = set()
    used_subsystems: set[str] = set()
    resume_enabled = not args.clean

    if resume_enabled and cfg.output_dir.exists():
        import tomllib

        from harbor.models.task.task import Task

        from task_factory.planner import PlannedTask
        from task_factory.synthesizer import SynthesizedTask
        from task_factory.verifier import PytestSummary, run_mutation_testing

        for existing_dir in sorted(cfg.output_dir.glob(f"{prefix}*")):
            if not existing_dir.is_dir() or not Task.is_valid_dir(existing_dir):
                continue
            raw_toml = tomllib.loads((existing_dir / "task.toml").read_text(encoding="utf-8"))
            meta = raw_toml.get("metadata", {})
            if meta.get("base_commit") != analysis.base_commit:
                continue
            slug = existing_dir.name.removeprefix(prefix)
            subsystem = str(meta.get("subsystem", slug))
            cfg_resume = existing_dir / "tests" / "test_config.json"
            rcfg = json.loads(cfg_resume.read_text(encoding="utf-8")) if cfg_resume.is_file() else {}
            r_feat_name = str(rcfg.get("feature_test_file") or "")
            if r_feat_name and (existing_dir / "tests" / r_feat_name).is_file():
                feature_tests = [existing_dir / "tests" / r_feat_name]
            else:
                feature_tests = sorted((existing_dir / "tests").glob("test_feature_*")) or sorted(
                    (existing_dir / "tests").glob("TestFeature*")
                )
            if not feature_tests:
                continue
            feature_file = feature_tests[0]
            patch_file = existing_dir / "solution" / "solution.patch"
            fail_to_pass = json.loads((existing_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8"))
            pass_to_pass = json.loads((existing_dir / "tests" / "pass_to_pass.json").read_text(encoding="utf-8"))
            test_root = analysis.environment.test_paths[0] if analysis.environment.test_paths else "tests"
            rel_test = feature_file.name if test_root == "." else f"{test_root.rstrip('/')}/{feature_file.name}"
            with tempfile.TemporaryDirectory() as tmp_root:
                tmp_path = Path(tmp_root)
                worktree = tmp_path / "repo"
                _create_isolated_checkout(cfg.repo_path, analysis.base_commit, worktree)
                dest = worktree / rel_test
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(feature_file, dest)
                nop_feat = run_feature_tests(
                    worktree, py_exe, rel_test, tmp_path / "nop.xml",
                    env_spec=analysis.environment, timeout_sec=cfg.max_baseline_runtime_sec,
                )
                _run_cmd(["git", "-C", str(worktree), "apply", str(patch_file)], cwd=worktree, check=True)
                ora_feat = run_feature_tests(
                    worktree, py_exe, rel_test, tmp_path / "ora.xml",
                    env_spec=analysis.environment, timeout_sec=cfg.max_baseline_runtime_sec,
                )
                ora_reg = run_regression_tests(
                    worktree, py_exe, analysis.environment.test_paths, tmp_path / "reg.xml",
                    feature_test_rel=rel_test, excluded_set=set(allowed_failures),
                    env_spec=analysis.environment, timeout_sec=cfg.max_baseline_runtime_sec,
                )
                patch_text = patch_file.read_text(encoding="utf-8")
                mut = run_mutation_testing(
                    worktree, py_exe, rel_test, patch_text,
                    max_mutants=cfg.max_mutants_per_task, env_spec=analysis.environment,
                )
            if compute_reward(nop_feat, None) == 0.0 and compute_reward(ora_feat, ora_reg) == 1.0:
                used_slugs.add(slug)
                used_subsystems.add(subsystem.lower())
                task_dirs.append(existing_dir)
                verified_tasks.append(
                    VerifiedTask(
                        planned=PlannedTask(
                            task_slug=slug,
                            title=str(meta.get("title", slug)),
                            subsystem=subsystem,
                            difficulty=str(meta.get("difficulty", "medium")),
                            feature_summary=str(raw_toml.get("task", {}).get("description", "")),
                            behavior_rules=[],
                            target_files=[],
                            reference_test_files=[],
                            novelty_rationale="Resumed verified task.",
                        ),
                        synthesized=SynthesizedTask(
                            instruction_md=(existing_dir / "instruction.md").read_text(encoding="utf-8"),
                            edits=[],
                            test_code=feature_file.read_text(encoding="utf-8"),
                        ),
                        solution_patch=patch_text,
                        fail_to_pass=fail_to_pass,
                        pass_to_pass=pass_to_pass,
                        nop_feature=nop_feat,
                        nop_regression=PytestSummary(len(pass_to_pass), len(pass_to_pass), 0, 0, 0, 0, ""),
                        oracle_feature=ora_feat,
                        oracle_regression=ora_reg,
                        mutation=mut,
                        repair_attempts=0,
                        model_used="resumed",
                    )
                )
                console.print(f"  [green]RESUMED[/green] {existing_dir.name} ({subsystem})")

    remaining = max(0, cfg.num_tasks - len(verified_tasks))
    planned_tasks: list[PlannedTask] = []
    if remaining > 0:
        planned_tasks, plan_model = plan_feature_tasks(
            llm,
            analysis,
            num_tasks=remaining,
            exclude_slugs=used_slugs,
            exclude_subsystems=used_subsystems,
        )
        for idx, pt in enumerate(planned_tasks, len(verified_tasks) + 1):
            console.print(f"  {idx}. [bold]{pt.task_slug}[/bold] [{pt.subsystem} / {pt.difficulty}]: {pt.title}")
        console.print(f"Planned with model: [green]{plan_model}[/green]")

    console.rule("[bold blue]Step 3: Synthesize, Verify (nop/oracle/mutation), & Package")
    queue = list(planned_tasks)
    replacements_left = 10

    while len(verified_tasks) < cfg.num_tasks:
        if not queue:
            if replacements_left <= 0:
                break
            replacements_left -= 1
            console.print("  [cyan]Planning replacement feature task...[/cyan]")
            replacement, _ = plan_feature_tasks(
                llm,
                analysis,
                num_tasks=1,
                exclude_slugs=used_slugs,
                exclude_subsystems=used_subsystems,
            )
            queue.extend(replacement)
            continue

        planned = queue.pop(0)
        if planned.task_slug in used_slugs or planned.subsystem.lower() in used_subsystems:
            continue
        idx = len(verified_tasks) + 1
        console.print(f"\n[bold cyan][{idx}/{cfg.num_tasks}] Building {planned.task_slug}...[/bold cyan]")
        try:
            vt = synthesize_and_verify_task(
                llm,
                repo_path=cfg.repo_path,
                base_commit=analysis.base_commit,
                planned=planned,
                baseline_tests=analysis.collected_tests,
                python_exe=py_exe,
                max_repair_attempts=cfg.max_repair_attempts,
                max_mutants=cfg.max_mutants_per_task,
                run_full_regression=cfg.run_full_regression_during_verify,
                env_spec=analysis.environment,
                allowed_failures=allowed_failures,
                timeout_sec=cfg.max_baseline_runtime_sec,
                judge_llm=judge_llm,
                solver_llm=solver_llm,
                judge_models=cfg.judge_model_chain,
                solver_models=cfg.solver_model_chain,
                solver_attempts=cfg.solver_attempts,
                enable_spec_judge=cfg.enable_spec_judge,
                enable_blind_solver=cfg.enable_blind_solver,
                allow_fallback=cfg.allow_fallback,
            )
            task_dir, _ = package_harbor_task(
                cfg, vt, analysis.base_commit, allowed_failures=allowed_failures
            )
        except Exception as exc:
            used_slugs.add(planned.task_slug)
            used_subsystems.add(planned.subsystem.lower())
            console.print(f"  [yellow]Task {planned.task_slug} failed verification: {exc}[/yellow]")
            if replacements_left > 0:
                replacements_left -= 1
                console.print("  [cyan]Planning replacement feature task...[/cyan]")
                try:
                    replacement, _ = plan_feature_tasks(
                        llm,
                        analysis,
                        num_tasks=1,
                        exclude_slugs=used_slugs | {t.task_slug for t in queue},
                        exclude_subsystems=used_subsystems | {t.subsystem.lower() for t in queue},
                    )
                    queue.extend(replacement)
                except Exception as plan_exc:
                    console.print(f"  [yellow]Replacement planner failed: {plan_exc}[/yellow]")
                continue
            break

        used_slugs.add(planned.task_slug)
        used_subsystems.add(planned.subsystem.lower())
        verified_tasks.append(vt)
        task_dirs.append(task_dir)
        console.print(
            f"  [green]OK[/green] {task_dir.name} | nop={vt.nop_reward} | oracle={vt.oracle_reward} "
            f"| feature={vt.oracle_feature.passed}/{vt.oracle_feature.total} "
            f"| mutants killed={vt.mutation.killed_mutants}/{vt.mutation.total_mutants} "
            f"| repairs={vt.repair_attempts}"
        )

    if not verified_tasks:
        raise RuntimeError(f"Generated 0/{cfg.num_tasks} verified tasks for {analysis.repo_slug}.")
    if len(verified_tasks) < cfg.num_tasks:
        console.print(
            f"[yellow][WARNING] Generated {len(verified_tasks)}/{cfg.num_tasks} verified tasks; writing reports for verified subset.[/yellow]"
        )

    json_report, md_report = write_validation_reports(
        cfg.output_dir,
        repo_slug=cfg.repo_slug,
        base_commit=analysis.base_commit,
        verified_tasks=verified_tasks,
        task_dirs=task_dirs,
        llm_history=llm.call_history + judge_llm.call_history + solver_llm.call_history,
    )
    finished_at = datetime.now(UTC).isoformat()
    manifest_path = write_run_manifest(
        cfg.output_dir,
        repo_url=cfg.repo_url,
        repo_slug=cfg.repo_slug,
        base_commit=analysis.base_commit,
        python_version=cfg.python_version,
        install_command=cfg.install_command,
        test_runner=cfg.test_runner,
        test_paths=cfg.test_paths,
        models={
            "chain": cfg.model_chain,
            "solver_chain": cfg.solver_model_chain,
            "judge_chain": cfg.judge_model_chain,
            "pinned_model": cfg.pinned_model,
            "allow_fallback": cfg.allow_fallback,
            "used": sorted({vt.model_used for vt in verified_tasks}),
        },
        limits={
            "max_repo_mb": cfg.max_repo_mb,
            "max_baseline_runtime_sec": cfg.max_baseline_runtime_sec,
        },
        allowed_failures=allowed_failures,
        started_at=started_at,
        finished_at=finished_at,
        task_ids=[d.name for d in task_dirs],
    )

    table = Table(title="Generated Harbor Task Packages")
    table.add_column("Task ID")
    table.add_column("Subsystem")
    table.add_column("nop")
    table.add_column("oracle")
    table.add_column("Mutants Killed")
    for vt, tdir in zip(verified_tasks, task_dirs, strict=True):
        table.add_row(
            tdir.name,
            vt.planned.subsystem,
            str(vt.nop_reward),
            str(vt.oracle_reward),
            f"{vt.mutation.killed_mutants}/{vt.mutation.total_mutants}",
        )
    console.print("\n", table)
    console.print(f"Reports written to:\n  - {json_report}\n  - {md_report}\n  - {manifest_path}")
    return 0


def _discover_task_dirs(tasks_root: Path) -> list[Path]:
    direct = sorted(p for p in tasks_root.iterdir() if p.is_dir() and (p / "task.toml").exists())
    if direct:
        return direct
    nested: list[Path] = []
    for sub in sorted(p for p in tasks_root.iterdir() if p.is_dir()):
        nested.extend(sorted(p for p in sub.iterdir() if p.is_dir() and (p / "task.toml").exists()))
    return nested


def cmd_validate(args: argparse.Namespace) -> int:
    """Independently re-validate all generated Harbor task directories on disk."""
    import os
    import tomllib

    from harbor.lint.models import DEFAULT_RULES, LintRule
    from harbor.lint.task import lint_task
    from harbor.models.task.task import Task

    tasks_root = Path(args.tasks_dir).resolve()
    py_exe = _resolve_python(args.python)
    task_dirs = _discover_task_dirs(tasks_root)
    if not task_dirs:
        console.print(f"[red]No Harbor task directories found in {tasks_root}[/red]")
        return 1

    repo_cache: dict[str, Path] = {}
    all_ok = True
    for task_dir in task_dirs:
        meta = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8")).get("metadata", {})
        base_commit = meta["base_commit"]
        if getattr(args, "repo_url", None):
            prep = prepare_repo(args.repo_url, base_commit, workdir=Path(args.workdir))
            repo_path = prep.repo_path
        elif getattr(args, "repo", None):
            repo_path = Path(args.repo).resolve()
        elif meta.get("repo_url"):
            key = str(meta["repo_url"])
            if key not in repo_cache:
                repo_cache[key] = prepare_repo(key, base_commit, workdir=Path(args.workdir)).repo_path
            repo_path = repo_cache[key]
        else:
            console.print(f"[red]{task_dir.name}: missing --repo-url/--repo and metadata.repo_url[/red]")
            all_ok = False
            continue

        assert Task.is_valid_dir(task_dir), f"Invalid Harbor dir: {task_dir}"
        findings = lint_task(task_dir, selected_rules=DEFAULT_RULES - {LintRule.SHARED_VERIFIER})
        if findings:
            console.print(f"[red]Lint failures in {task_dir.name}: {findings}[/red]")
            all_ok = False
            continue

        cfg_file = task_dir / "tests" / "test_config.json"
        task_cfg = json.loads(cfg_file.read_text(encoding="utf-8")) if cfg_file.is_file() else {}
        if task_cfg.get("feature_test_file") and (task_dir / "tests" / str(task_cfg["feature_test_file"])).is_file():
            feature_file = task_dir / "tests" / str(task_cfg["feature_test_file"])
        else:
            feature_tests = sorted((task_dir / "tests").glob("test_feature_*"))
            feature_file = feature_tests[0]
        patch_file = task_dir / "solution" / "solution.patch"
        fail_to_pass = json.loads((task_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8"))
        allowed_path = task_dir / "tests" / "allowed_failures.json"
        allowed_failures = json.loads(allowed_path.read_text(encoding="utf-8")) if allowed_path.is_file() else []
        env_spec = detect_environment(repo_path)

        with tempfile.TemporaryDirectory() as tmp_root:
            tmp_path = Path(tmp_root)
            worktree = tmp_path / "repo"
            _create_isolated_checkout(repo_path, base_commit, worktree)
            test_root = env_spec.test_paths[0] if env_spec.test_paths else "tests"
            rel_test = feature_file.name if test_root == "." else f"{test_root.rstrip('/')}/{feature_file.name}"
            dest_test = worktree / rel_test
            dest_test.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(feature_file, dest_test)

            collected = (
                _collect_nodeids(worktree, py_exe, rel_test, env_spec=env_spec)[0]
                if env_spec.language == "python"
                else fail_to_pass
            )
            nop_feat = run_feature_tests(worktree, py_exe, rel_test, tmp_path / "nop_feat.xml", env_spec=env_spec)
            nop_reg = run_regression_tests(
                worktree,
                py_exe,
                env_spec.test_paths or [test_root],
                tmp_path / "nop_reg.xml",
                feature_test_rel=rel_test,
                excluded_set=set(allowed_failures),
                env_spec=env_spec,
            )
            nop_reward = compute_reward(nop_feat, nop_reg)

            apply_proc = _run_cmd(["git", "-C", str(worktree), "apply", str(patch_file)], cwd=worktree)
            if apply_proc.returncode != 0:
                console.print(f"[red]{task_dir.name}: git apply failed: {apply_proc.stderr}[/red]")
                all_ok = False
                continue

            ora_feat = run_feature_tests(worktree, py_exe, rel_test, tmp_path / "ora_feat.xml", env_spec=env_spec)
            ora_reg = run_regression_tests(
                worktree,
                py_exe,
                env_spec.test_paths or [test_root],
                tmp_path / "ora_reg.xml",
                feature_test_rel=rel_test,
                excluded_set=set(allowed_failures),
                env_spec=env_spec,
            )
            ora_reward = compute_reward(ora_feat, ora_reg)

            passed = (
                nop_reward == 0.0
                and ora_reward == 1.0
                and (env_spec.language != "python" or set(collected) == set(fail_to_pass))
            )
            if not passed:
                all_ok = False
            status = "[green]PASS[/green]" if passed else "[red]FAIL[/red]"
            console.print(
                f"{status} {task_dir.name}: nop={nop_reward} ({nop_feat.passed}/{nop_feat.total}), "
                f"oracle={ora_reward} ({ora_feat.passed}/{ora_feat.total}), "
                f"reg_failed={ora_reg.failed}"
            )

        if args.docker:
            env = os.environ.copy()
            docker_bin = Path(r"C:\Program Files\Docker\Docker\resources\bin")
            if shutil.which("docker") is None and docker_bin.is_dir():
                env["PATH"] = f"{docker_bin};{env.get('PATH', '')}"
            harbor_exe = Path(sys.executable).parent / ("harbor.exe" if sys.platform == "win32" else "harbor")
            for agent in ("nop", "oracle"):
                out_dir = tasks_root / "_harbor_runs" / f"{task_dir.name}_{agent}"
                subprocess.run(
                    [str(harbor_exe), "run", "-p", str(task_dir), "-a", agent, "-k", "1", "-o", str(out_dir), "--no-delete", "-y"],
                    env=env,
                    check=True,
                )

    return 0 if all_ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Automated Coding Task Factory (Harbor v0.25.x)")
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo-url", default=None, help="GitHub HTTPS repository URL (https://github.com/owner/name).")
    common.add_argument("--ref", default=None, help="Tag, branch, or SHA to checkout (resolved to full SHA).")
    common.add_argument("--repo", default=None, help="[DEPRECATED] Path to local git repository.")
    common.add_argument("--base-commit", default=None, help="[DEPRECATED] Base commit or ref (use --ref).")
    common.add_argument("--repo-slug", default=None, help="Override owner/repo slug for local clones.")
    common.add_argument("--workdir", default="workdir", help="Directory where GitHub clones are stored.")
    common.add_argument("--max-repo-mb", type=int, default=DEFAULT_MAX_REPO_MB, help="Maximum allowed repo size in MB.")
    common.add_argument("--python", default=None, help="Python executable for running pytest.")

    p_doc = sub.add_parser("doctor", help="Check Python, API key, git, Docker, network, and disk prerequisites.")
    p_doc.add_argument("--strict", action="store_true", help="Exit non-zero on WARN as well as FAIL.")
    p_doc.set_defaults(func=cmd_doctor)

    p_analyze = sub.add_parser("analyze", parents=[common], help="Inspect repository environment, AST, and test suite.")
    p_analyze.set_defaults(func=cmd_analyze)

    p_gen = sub.add_parser("generate", parents=[common], help="Generate and verify Harbor task packages.")
    p_gen.add_argument("--output-dir", default="generated_tasks")
    p_gen.add_argument("--num-tasks", type=int, default=5)
    p_gen.add_argument("--max-repairs", type=int, default=3)
    p_gen.add_argument("--max-mutants", type=int, default=4)
    p_gen.add_argument("--max-suite-runtime", type=int, default=DEFAULT_MAX_BASELINE_RUNTIME_SEC)
    p_gen.add_argument("--models", default=",".join(DEFAULT_MODEL_CHAIN))
    p_gen.add_argument("--solver-models", default=",".join(DEFAULT_SOLVER_MODEL_CHAIN))
    p_gen.add_argument("--judge-models", default=",".join(DEFAULT_JUDGE_MODEL_CHAIN))
    p_gen.add_argument("--solver-attempts", type=int, default=3, help="Number of blind-solver tries per task (N).")
    p_gen.add_argument("--pin-model", default=None, help="Pin a specific Gemini model for generation.")
    p_gen.add_argument("--no-fallback", action="store_true", help="Disallow falling back to secondary models.")
    p_gen.add_argument("--skip-blind-solver", action="store_true", help="Disable the blind-solver gate.")
    p_gen.add_argument("--skip-spec-judge", action="store_true", help="Disable the LLM spec-coverage & overfit judge.")
    p_gen.add_argument("--fast-regression", action="store_true", help="Run targeted reference regression tests during repair loops.")
    p_gen.add_argument("--allow-baseline-failures", action="store_true", help="Record baseline failures and exclude from pass_to_pass instead of aborting.")
    mode_group = p_gen.add_mutually_exclusive_group()
    mode_group.add_argument("--resume", action="store_true", help="Resume verified tasks in output-dir (default).")
    mode_group.add_argument("--clean", action="store_true", help="Remove previously generated tasks first.")
    p_gen.set_defaults(func=cmd_generate)

    p_val = sub.add_parser("validate", help="Re-validate packaged Harbor task directories.")
    p_val.add_argument("--tasks-dir", default="generated_tasks")
    p_val.add_argument("--repo-url", default=None)
    p_val.add_argument("--repo", default=None, help="[DEPRECATED] Local repository path.")
    p_val.add_argument("--workdir", default="workdir")
    p_val.add_argument("--python", default=None)
    p_val.add_argument("--docker", action="store_true", help="Also execute `harbor run` in Docker.")
    p_val.set_defaults(func=cmd_validate)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (
        UnsupportedRepositoryError,
        BaselineGateError,
        PathEscapeError,
        LLMGenerationError,
        FileNotFoundError,
        ValueError,
        RuntimeError,
    ) as exc:
        if os.getenv("TASK_FACTORY_DEBUG", "").strip() == "1":
            raise
        console.print(f"[bold red][ERROR][/bold red] {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
