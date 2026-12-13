"""Synthesize instruction.md, reference patch edits, and language-appropriate feature tests."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from task_factory.languages import feature_test_relpath, get_language_profile
from task_factory.llm import GeminiClient
from task_factory.planner import PlannedTask

if TYPE_CHECKING:
    from task_factory.repo_analyzer import EnvironmentSpec


class FileEdit(BaseModel):
    """Exact search-and-replace edit against a repository file."""

    path: str = Field(..., description="Relative path from repository root.")
    search: str = Field(
        ...,
        description="Exact verbatim multi-line snippet present once in the file.",
    )
    replace: str = Field(
        ...,
        description="Replacement multi-line snippet implementing the feature.",
    )


class SynthesizedTask(BaseModel):
    """LLM-generated task artifacts prior to git-diff export and verification."""

    instruction_md: str = Field(
        ...,
        description="Complete, self-contained Markdown specification shown to the evaluated coding agent. Must NOT contain the solution patch or test code.",
    )
    edits: list[FileEdit] = Field(
        ...,
        description="Ordered list of exact search-and-replace edits implementing the feature.",
    )
    test_code: str = Field(
        ...,
        description="Complete standalone test file for the detected language testing the new feature thoroughly (all checks FAIL on unmodified repo and ALL PASS after edits).",
    )


_SYNTH_SYSTEM_PROMPT = """You are an expert software engineer creating high-precision polyglot Harbor coding benchmark tasks.

Strict constraints:
1. instruction_md is the ONLY file the evaluated AI coding agent sees:
   - Specify exact public function/class/parameter/method/CLI names, types, default values, return values, exceptions/errors, and edge cases.
   - Describe what to build clearly and professionally without leaking internal patch diffs or quoting test assertions verbatim.
   - Mention backward-compatibility expectations so existing tests remain unaffected.
2. edits:
   - Every `search` string MUST appear verbatim (character-for-character, including indentation) in the provided file content and be unique enough to match once.
   - Keep edits clean, minimal, well-typed, and strictly backward-compatible: new behaviors on existing functions MUST be opt-in (new optional flags disabled by default or new exported functions) so zero existing tests break.
   - Do NOT modify any existing test files in `edits`.
3. test_code:
   - Follow the exact language test harness instructions provided in the user prompt.
   - Include 4 to 8 focused test cases covering happy paths, edge cases, error/validation cases, and interaction with existing features.
   - CRITICAL: EVERY test case in `test_code` MUST FAIL when run against the unmodified base commit, and MUST PASS when `edits` are applied. Do NOT include trivial tests that already pass before the feature is implemented.
   - Do NOT use network calls, external credentials, or flaky timing assertions."""


def _read_bounded(path: Path, max_chars: int) -> str:
    text = path.read_text(encoding="utf-8")
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n# ... [truncated for context budget] ...\n"


def _find_top_level_inits(repo_path: Path) -> list[Path]:
    """Locate package top-level ``__init__.py`` files cleanly for any Python layout."""
    candidates: list[Path] = []
    src_dir = repo_path / "src"
    if src_dir.is_dir():
        candidates.extend(sorted(src_dir.glob("*/__init__.py")))
    for child in sorted(repo_path.iterdir()):
        if child.is_dir() and child.name not in {"tests", "test", "src", ".git", ".venv", "venv"}:
            init_file = child / "__init__.py"
            if init_file.is_file():
                candidates.append(init_file)
    root_init = repo_path / "__init__.py"
    if root_init.is_file():
        candidates.append(root_init)
    return candidates


def _build_source_context(repo_path: Path, task: PlannedTask) -> str:
    sections: list[str] = []
    # Always include package top-level __init__.py so exports are exact.
    for init_path in _find_top_level_inits(repo_path)[:2]:
        init_rel = init_path.relative_to(repo_path).as_posix()
        if init_rel not in task.target_files:
            sections.append(
                f"=== PACKAGE TOP-LEVEL EXPORTS ({init_rel}) ===\n"
                + _read_bounded(init_path, max_chars=8_000)
            )

    for rel in task.target_files:
        full = repo_path / rel
        if full.exists():
            # Target source files need full text so search blocks match verbatim.
            content = full.read_text(encoding="utf-8")
            sections.append(f"=== TARGET FILE: {rel} ===\n{content}")
    for rel in task.reference_test_files:
        full = repo_path / rel
        if full.exists():
            content = _read_bounded(full, max_chars=8_000)
            sections.append(f"=== REFERENCE TEST STYLE: {rel} ===\n{content}")
    return "\n\n".join(sections)


def _language_instructions(env_spec: EnvironmentSpec | None, task: PlannedTask) -> str:
    lang = env_spec.language if env_spec else "python"
    profile = get_language_profile(lang)
    test_rel = feature_test_relpath(env_spec, task.task_slug)
    extra = ""
    if lang in {"javascript", "typescript", "web"}:
        extra = (
            "JS/Node Constraint: Import pure `.js`/`.mjs` modules cleanly with relative paths (`../src/...`, `../api/...`). "
            "Do NOT raw-import `.jsx`/`.tsx` files in `node --test` unless bundled with `esbuild`.\n"
        )
    return (
        f"Language: {profile.display_name} ({lang})\n"
        f"Feature Test File Path: {test_rel}\n"
        f"Test Harness Convention: {profile.syntax_hint}\n"
        f"{extra}"
    )


def synthesize_task(
    llm: GeminiClient,
    repo_path: Path,
    task: PlannedTask,
    *,
    env_spec: EnvironmentSpec | None = None,
) -> tuple[SynthesizedTask, str]:
    """Synthesize specification, reference edits, and feature tests for ``task``."""
    source_context = _build_source_context(repo_path, task)
    rules_text = "\n".join(f"- {rule}" for rule in task.behavior_rules)
    user_prompt = (
        f"{_language_instructions(env_spec, task)}"
        f"Task Slug: {task.task_slug}\n"
        f"Title: {task.title}\n"
        f"Subsystem: {task.subsystem}\n"
        f"Difficulty: {task.difficulty}\n"
        f"Feature Summary: {task.feature_summary}\n"
        f"Behavior Rules:\n{rules_text}\n\n"
        f"Target Files: {', '.join(task.target_files)}\n\n"
        f"{source_context}\n"
    )
    return llm.generate_structured(
        system_prompt=_SYNTH_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=SynthesizedTask,
    )


def repair_task(
    llm: GeminiClient,
    repo_path: Path,
    task: PlannedTask,
    previous: SynthesizedTask,
    *,
    failure_stage: str,
    failure_output: str,
    env_spec: EnvironmentSpec | None = None,
) -> tuple[SynthesizedTask, str]:
    """Repair a synthesized task using exact failure feedback from local verification."""
    source_context = _build_source_context(repo_path, task)
    edits_summary = "\n".join(
        f"Edit in {e.path}:\nSEARCH:\n{e.search}\nREPLACE:\n{e.replace}\n---"
        for e in previous.edits
    )
    user_prompt = (
        f"{_language_instructions(env_spec, task)}"
        f"Task Slug: {task.task_slug} ({task.title})\n"
        f"Failure Stage: {failure_stage}\n"
        f"Failure Output:\n{failure_output[-6000:]}\n\n"
        f"Previous instruction.md:\n{previous.instruction_md}\n\n"
        f"Previous edits:\n{edits_summary}\n\n"
        f"Previous test_code:\n{previous.test_code}\n\n"
        "Fix the root cause so that:\n"
        "1. Every FileEdit.search matches verbatim in the target file below.\n"
        "2. Against the UNMODIFIED repo, ALL tests in test_code FAIL (0 passed).\n"
        "3. Against the PATCHED repo, ALL tests in test_code PASS AND all existing repository tests PASS.\n"
        "4. If Failure Stage is `oracle_regression_failure`, your edit broke an existing test by altering default behavior "
        "(e.g., global caching/state or changed default return values). Make the new feature strictly opt-in or isolated so existing callers behave 100% identically.\n"
        "5. Preserve passing tests and only adjust the broken test assertion or implementation line shown in Failure Output.\n"
        "6. instruction_md stays completely consistent with the implementation and tests.\n\n"
        f"{source_context}\n"
    )
    return llm.generate_structured(
        system_prompt=_SYNTH_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=SynthesizedTask,
    )
