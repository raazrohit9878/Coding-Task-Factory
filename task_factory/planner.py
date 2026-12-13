"""Feature-development task planner with cross-subsystem diversity enforcement."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from task_factory.llm import GeminiClient
from task_factory.repo_analyzer import RepoAnalysis

_BUGFIX_TERMS = (
    "fix bug",
    "bug fix",
    "bugfix",
    "crash fix",
    "fix broken",
    "repair broken",
)


class PlannedTask(BaseModel):
    """A planned feature-development task targeting a specific subsystem."""

    task_slug: str = Field(
        ...,
        description="Short lowercase snake_case identifier (e.g., 'env_prefix_inheritance').",
    )
    title: str = Field(..., description="Concise human-readable feature title.")
    subsystem: str = Field(
        ...,
        description="Distinct library subsystem (e.g., 'formatting', 'types', 'core_options', 'decorators', 'testing', 'termui', 'shell_completion').",
    )
    difficulty: str = Field(..., description="One of: easy, medium, hard.")
    feature_summary: str = Field(
        ...,
        description="2-4 sentence summary of the new user-facing feature or behavior extension.",
    )
    behavior_rules: list[str] = Field(
        ...,
        description="4-7 concrete behavioral rules, edge cases, and backward-compatibility guarantees.",
    )
    target_files: list[str] = Field(
        ...,
        description="1 to 3 relative source file paths from the repository to modify.",
    )
    reference_test_files: list[str] = Field(
        ...,
        description="1 to 2 existing test file paths in tests/ to mirror conventions from.",
    )
    novelty_rationale: str = Field(
        ...,
        description="Explanation of why this is a realistic new feature not already present at base_commit and not a bug fix.",
    )


class TaskPlanBatch(BaseModel):
    """Structured batch of planned feature tasks."""

    tasks: list[PlannedTask]


_PLANNER_SYSTEM_PROMPT = """You are a senior software benchmark architect designing realistic, self-contained feature-development tasks across any programming language for evaluating AI coding agents.

Rules:
1. Every task MUST introduce a genuinely NEW feature or explicit behavioral extension that does NOT already exist in the repository at base_commit.
2. Bug-fix tasks are strictly FORBIDDEN. Do not propose fixing broken existing behavior.
3. Each task in the batch MUST target a DIFFERENT subsystem and mechanism (no rewording, renaming, or minor parameter tweaks of another task in the batch).
4. Keep each feature scoped cleanly to 1-3 source files so it is solvable, unambiguous, testable with the repository's native test runner, and preserves 100% of existing regression tests.
5. Do NOT require external network access, real credentials, OS-specific GUI windows, or extra third-party runtime dependencies.
6. Use only real file paths present in the repository summary."""


def _normalize_slug(slug: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", slug.strip().lower()).strip("_")
    return cleaned[:48] or "feature_task"


def _validate_plan_batch(
    batch: TaskPlanBatch,
    analysis: RepoAnalysis,
    expected_count: int,
) -> list[PlannedTask]:
    if len(batch.tasks) < expected_count:
        raise ValueError(
            f"Planner returned {len(batch.tasks)} tasks, expected {expected_count}."
        )

    valid_sources = {m.rel_path for m in analysis.modules}
    valid_tests = set(analysis.test_files)
    seen_slugs: set[str] = set()
    seen_subsystems: set[str] = set()
    selected: list[PlannedTask] = []

    for task in batch.tasks:
        slug = _normalize_slug(task.task_slug)
        subsystem = task.subsystem.strip().lower()
        combined_text = f"{task.title} {task.feature_summary}".lower()
        if any(term in combined_text for term in _BUGFIX_TERMS):
            raise ValueError(f"Task {slug!r} appears to be a bug-fix task.")
        if slug in seen_slugs:
            raise ValueError(f"Duplicate task slug generated: {slug!r}")
        if subsystem in seen_subsystems:
            raise ValueError(f"Duplicate subsystem generated: {subsystem!r}")

        filtered_targets = [p for p in task.target_files if p in valid_sources]
        if not filtered_targets:
            raise ValueError(
                f"Task {slug!r} referenced invalid target_files: {task.target_files}"
            )
        filtered_refs = [p for p in task.reference_test_files if p in valid_tests]
        if not filtered_refs and analysis.test_files:
            filtered_refs = [analysis.test_files[0]]

        difficulty = task.difficulty.strip().lower()
        if difficulty not in {"easy", "medium", "hard"}:
            difficulty = "medium"

        seen_slugs.add(slug)
        seen_subsystems.add(subsystem)
        selected.append(
            task.model_copy(
                update={
                    "task_slug": slug,
                    "difficulty": difficulty,
                    "target_files": filtered_targets[:3],
                    "reference_test_files": filtered_refs[:2],
                }
            )
        )
        if len(selected) == expected_count:
            break

    return selected


def plan_feature_tasks(
    llm: GeminiClient,
    analysis: RepoAnalysis,
    *,
    num_tasks: int = 5,
    max_attempts: int = 3,
    exclude_slugs: set[str] | None = None,
    exclude_subsystems: set[str] | None = None,
) -> tuple[list[PlannedTask], str]:
    """Plan ``num_tasks`` distinct, cross-subsystem feature tasks for ``analysis``."""
    excluded_note = ""
    if exclude_slugs or exclude_subsystems:
        excluded_note = (
            f"\nDo NOT reuse these already-used slugs: {sorted(exclude_slugs or set())}\n"
            f"Do NOT reuse these already-covered subsystems: {sorted(exclude_subsystems or set())}\n"
        )
    js_hint = (
        "- For JavaScript/React repositories using `node --test`, prefer pure `.js`/`.mjs` business-logic, "
        "API, helper, or service modules over `.jsx` UI components unless a bundler is configured.\n"
        if analysis.environment.language in {"javascript", "typescript", "web"}
        else ""
    )
    base_prompt = (
        f"Analyze the {analysis.environment.language} repository below and design exactly {num_tasks} distinct, "
        f"realistic feature-development tasks across {num_tasks} different subsystems.\n\n"
        f"{analysis.to_prompt_context()}\n\n"
        "Requirements:\n"
        "- Target clearly different areas of the codebase.\n"
        "- Prefer focused modules or targeted methods so edits are clean and deterministic.\n"
        f"{js_hint}"
        "- Make each feature concrete and deterministic so an engineer can write "
        f"an exact specification and comprehensive automated tests ({analysis.environment.test_runner}).\n"
        "- Ensure existing tests continue passing unchanged (new behaviors MUST be opt-in or separate exports).\n"
        f"{excluded_note}"
    )

    feedback = ""
    last_err: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        prompt = base_prompt if not feedback else f"{base_prompt}\nPrevious validation error to fix:\n{feedback}\n"
        batch, model_used = llm.generate_structured(
            system_prompt=_PLANNER_SYSTEM_PROMPT,
            user_prompt=prompt,
            schema=TaskPlanBatch,
        )
        try:
            validated = _validate_plan_batch(batch, analysis, num_tasks)
            for item in validated:
                if exclude_slugs and item.task_slug in exclude_slugs:
                    raise ValueError(f"Slug {item.task_slug!r} is already used.")
                if exclude_subsystems and item.subsystem.lower() in {s.lower() for s in exclude_subsystems}:
                    raise ValueError(f"Subsystem {item.subsystem!r} is already covered.")
            return validated, model_used
        except ValueError as exc:
            last_err = exc
            feedback = str(exc)

    raise RuntimeError(
        f"Failed to produce {num_tasks} diverse tasks after {max_attempts} attempts: {last_err}"
    )
