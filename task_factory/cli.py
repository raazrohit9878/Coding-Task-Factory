"""Command-line interface for the Coding Task Factory pipeline."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from rich.console import Console
from rich.table import Table

from task_factory.config import DEFAULT_MODEL_CHAIN, FactoryConfig
from task_factory.llm import GeminiClient
from task_factory.packager import package_harbor_task
from task_factory.planner import plan_feature_tasks
from task_factory.repo_analyzer import analyze_repository
from task_factory.reporter import write_validation_reports
from task_factory.verifier import (
    VerifiedTask,
    _collect_nodeids,
    _create_isolated_checkout,
    _run_cmd,
    _run_pytest_with_junit,
    compute_reward,
    synthesize_and_verify_task,
)

console = Console()


def _resolve_python(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    return Path(sys.executable).resolve()


def cmd_analyze(args: argparse.Namespace) -> int:
    py_exe = _resolve_python(args.python)
    analysis = analyze_repository(
        Path(args.repo),
        base_commit=args.base_commit,
        repo_slug=args.repo_slug,
        repo_url=args.repo_url,
        python_exe=py_exe,
    )
    console.print(analysis.to_prompt_context())
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    py_exe = _resolve_python(args.python)
    models = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else list(DEFAULT_MODEL_CHAIN)
    cfg = FactoryConfig(
        repo_path=Path(args.repo).resolve(),
        output_dir=Path(args.output_dir).resolve(),
        base_commit=args.base_commit,
        repo_slug=args.repo_slug,
        repo_url=args.repo_url,
        num_tasks=args.num_tasks,
        max_repair_attempts=args.max_repairs,
        max_mutants_per_task=args.max_mutants,
        model_chain=models,
        run_full_regression_during_verify=not args.fast_regression,
        python_executable=py_exe,
    )

    console.rule("[bold blue]Step 1: Repository Analysis")
    analysis = analyze_repository(
        cfg.repo_path,
        base_commit=cfg.base_commit,
        repo_slug=cfg.repo_slug,
        repo_url=cfg.repo_url,
        python_exe=py_exe,
    )
    cfg.repo_license = analysis.license_name
    console.print(
        f"Analyzed [bold]{analysis.repo_slug}[/bold] @ [cyan]{analysis.base_commit}[/cyan] "
        f"({len(analysis.modules)} modules, {len(analysis.collected_tests)} baseline tests)"
    )

    llm = GeminiClient(cfg.model_chain)

    console.rule("[bold blue]Step 2: Planning Diverse Feature Tasks")
    verified_tasks: list[VerifiedTask] = []
    task_dirs: list[Path] = []
    used_slugs: set[str] = set()
    used_subsystems: set[str] = set()

    if args.resume and cfg.output_dir.exists():
        import tomllib
        from harbor.models.task.task import Task
        from task_factory.planner import PlannedTask
        from task_factory.synthesizer import SynthesizedTask
        from task_factory.verifier import MutationReport, PytestSummary, run_mutation_testing

        for existing_dir in sorted(cfg.output_dir.glob("click__*")):
            if not existing_dir.is_dir() or not Task.is_valid_dir(existing_dir):
                continue
            raw_toml = tomllib.loads((existing_dir / "task.toml").read_text(encoding="utf-8"))
            meta = raw_toml.get("metadata", {})
            slug = existing_dir.name.removeprefix("click__")
            subsystem = str(meta.get("subsystem", slug))
            feature_tests = sorted((existing_dir / "tests").glob("test_feature_*.py"))
            if not feature_tests:
                continue
            feature_file = feature_tests[0]
            patch_file = existing_dir / "solution" / "solution.patch"
            fail_to_pass = json.loads((existing_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8"))
            pass_to_pass = json.loads((existing_dir / "tests" / "pass_to_pass.json").read_text(encoding="utf-8"))
            with tempfile.TemporaryDirectory() as tmp_root:
                tmp_path = Path(tmp_root)
                worktree = tmp_path / "repo"
                _create_isolated_checkout(cfg.repo_path, analysis.base_commit, worktree)
                rel_test = f"tests/{feature_file.name}"
                shutil.copy2(feature_file, worktree / rel_test)
                nop_feat = _run_pytest_with_junit(worktree, py_exe, [rel_test], tmp_path / "nop.xml")
                _run_cmd(["git", "-C", str(worktree), "apply", str(patch_file)], cwd=worktree, check=True)
                ora_feat = _run_pytest_with_junit(worktree, py_exe, [rel_test], tmp_path / "ora.xml")
                ora_reg = _run_pytest_with_junit(worktree, py_exe, ["tests"], tmp_path / "reg.xml", extra_args=[f"--ignore={rel_test}"])
                patch_text = patch_file.read_text(encoding="utf-8")
                mut = run_mutation_testing(worktree, py_exe, rel_test, patch_text, max_mutants=cfg.max_mutants_per_task)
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
    planned_tasks = []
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

    if cfg.output_dir.exists() and args.clean and not args.resume:
        for child in cfg.output_dir.iterdir():
            if child.is_dir() and child.name.startswith("click__"):
                shutil.rmtree(child)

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
            )
            task_dir, _ = package_harbor_task(cfg, vt, analysis.base_commit)
        except Exception as exc:
            used_slugs.add(planned.task_slug)
            used_subsystems.add(planned.subsystem.lower())
            console.print(f"  [yellow]Task {planned.task_slug} failed verification: {exc}[/yellow]")
            if replacements_left > 0:
                replacements_left -= 1
                console.print("  [cyan]Planning replacement feature task...[/cyan]")
                replacement, _ = plan_feature_tasks(
                    llm,
                    analysis,
                    num_tasks=1,
                    exclude_slugs=used_slugs | {t.task_slug for t in queue},
                    exclude_subsystems=used_subsystems | {t.subsystem.lower() for t in queue},
                )
                queue.extend(replacement)
                continue
            raise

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

    if len(verified_tasks) < cfg.num_tasks:
        raise RuntimeError(f"Generated only {len(verified_tasks)}/{cfg.num_tasks} verified tasks.")

    json_report, md_report = write_validation_reports(
        cfg.output_dir,
        repo_slug=cfg.repo_slug,
        base_commit=analysis.base_commit,
        verified_tasks=verified_tasks,
        task_dirs=task_dirs,
        llm_history=llm.call_history,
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
    console.print(f"Reports written to:\n  - {json_report}\n  - {md_report}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    """Independently re-validate all generated Harbor task directories on disk."""
    import tomllib
    from harbor.lint.models import DEFAULT_RULES, LintRule
    from harbor.lint.task import lint_task
    from harbor.models.task.task import Task

    tasks_root = Path(args.tasks_dir).resolve()
    repo_path = Path(args.repo).resolve()
    py_exe = _resolve_python(args.python)
    task_dirs = sorted(p for p in tasks_root.iterdir() if p.is_dir() and (p / "task.toml").exists())
    if not task_dirs:
        console.print(f"[red]No Harbor task directories found in {tasks_root}[/red]")
        return 1

    all_ok = True
    for task_dir in task_dirs:
        meta = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8")).get("metadata", {})
        base_commit = meta["base_commit"]
        assert Task.is_valid_dir(task_dir), f"Invalid Harbor dir: {task_dir}"
        findings = lint_task(task_dir, selected_rules=DEFAULT_RULES - {LintRule.SHARED_VERIFIER})
        if findings:
            console.print(f"[red]Lint failures in {task_dir.name}: {findings}[/red]")
            all_ok = False
            continue

        feature_tests = sorted((task_dir / "tests").glob("test_feature_*.py"))
        feature_file = feature_tests[0]
        patch_file = task_dir / "solution" / "solution.patch"
        fail_to_pass = json.loads((task_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmp_root:
            tmp_path = Path(tmp_root)
            worktree = tmp_path / "repo"
            _create_isolated_checkout(repo_path, base_commit, worktree)
            dest_test = worktree / "tests" / feature_file.name
            shutil.copy2(feature_file, dest_test)
            rel_test = f"tests/{feature_file.name}"

            collected, _ = _collect_nodeids(worktree, py_exe, rel_test)
            nop_feat = _run_pytest_with_junit(worktree, py_exe, [rel_test], tmp_path / "nop_feat.xml")
            nop_reg = _run_pytest_with_junit(
                worktree, py_exe, ["tests"], tmp_path / "nop_reg.xml", extra_args=[f"--ignore={rel_test}"]
            )
            nop_reward = compute_reward(nop_feat, nop_reg)

            apply_proc = _run_cmd(["git", "-C", str(worktree), "apply", str(patch_file)], cwd=worktree)
            if apply_proc.returncode != 0:
                console.print(f"[red]{task_dir.name}: git apply failed: {apply_proc.stderr}[/red]")
                all_ok = False
                continue

            ora_feat = _run_pytest_with_junit(worktree, py_exe, [rel_test], tmp_path / "ora_feat.xml")
            ora_reg = _run_pytest_with_junit(
                worktree, py_exe, ["tests"], tmp_path / "ora_reg.xml", extra_args=[f"--ignore={rel_test}"]
            )
            ora_reward = compute_reward(ora_feat, ora_reg)

            passed = (
                nop_reward == 0.0
                and ora_reward == 1.0
                and set(collected) == set(fail_to_pass)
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
            import os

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
    common.add_argument("--repo", default="repos/click", help="Path to local git repository.")
    common.add_argument("--base-commit", default=None, help="40-char base commit or ref (defaults to HEAD).")
    common.add_argument("--repo-slug", default="pallets/click")
    common.add_argument("--repo-url", default="https://github.com/pallets/click")
    common.add_argument("--python", default=None, help="Python executable for running pytest.")

    p_analyze = sub.add_parser("analyze", parents=[common], help="Inspect repository AST and test suite.")
    p_analyze.set_defaults(func=cmd_analyze)

    p_gen = sub.add_parser("generate", parents=[common], help="Generate and verify Harbor task packages.")
    p_gen.add_argument("--output-dir", default="generated_tasks")
    p_gen.add_argument("--num-tasks", type=int, default=5)
    p_gen.add_argument("--max-repairs", type=int, default=3)
    p_gen.add_argument("--max-mutants", type=int, default=4)
    p_gen.add_argument("--models", default=",".join(DEFAULT_MODEL_CHAIN))
    p_gen.add_argument("--fast-regression", action="store_true", help="Run targeted reference regression tests during repair loops.")
    p_gen.add_argument("--clean", action="store_true", help="Remove previously generated click__* folders first.")
    p_gen.add_argument("--resume", action="store_true", help="Keep and re-verify already generated click__* tasks in output-dir.")
    p_gen.set_defaults(func=cmd_generate)

    p_val = sub.add_parser("validate", help="Re-validate packaged Harbor task directories.")
    p_val.add_argument("--tasks-dir", default="generated_tasks")
    p_val.add_argument("--repo", default="repos/click")
    p_val.add_argument("--python", default=None)
    p_val.add_argument("--docker", action="store_true", help="Also execute `harbor run` in Docker.")
    p_val.set_defaults(func=cmd_validate)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
