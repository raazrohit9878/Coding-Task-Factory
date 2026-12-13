"""Synthesize instruction.md, reference patch edits, and pytest feature tests."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from task_factory.llm import GeminiClient
from task_factory.planner import PlannedTask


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
        description="Complete standalone pytest file testing the new feature thoroughly (6-10 deterministic tests that ALL fail on the unmodified repo and ALL pass once the edits are applied).",
    )


_SYNTH_SYSTEM_PROMPT = """You are an expert Python library engineer creating high-precision Harbor coding benchmark tasks.

Strict constraints:
1. instruction_md is the ONLY file the evaluated AI coding agent sees:
   - Specify exact public function/class/parameter/attribute names, types, default values, return values, exceptions, and edge cases.
   - Describe what to build clearly and professionally without leaking internal patch diffs or quoting test assertions verbatim.
   - Mention backward-compatibility expectations so existing tests remain unaffected.
2. edits:
   - Every `search` string MUST appear verbatim (character-for-character, including indentation) in the provided file content and be unique enough to match once.
   - Keep edits clean, minimal, well-typed (compatible with Python >=3.10 and `from __future__ import annotations`), and follow the repository's coding style.
   - Do NOT modify any existing test files in `edits`.
3. test_code:
   - Write a standalone pytest module importing from the repository's public API or modules.
   - Include 6 to 10 focused test functions covering happy paths, edge cases, error/validation cases, and interaction with existing features.
   - CRITICAL: EVERY test function in `test_code` MUST FAIL when run against the unmodified base commit, and MUST PASS when `edits` are applied. Do NOT include trivial tests that already pass before the feature is implemented.
   - Do NOT use network calls, external binaries, or flaky timing assertions."""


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


def synthesize_task(
    llm: GeminiClient,
    repo_path: Path,
    task: PlannedTask,
) -> tuple[SynthesizedTask, str]:
    """Synthesize specification, reference edits, and pytest suite for ``task``."""
    source_context = _build_source_context(repo_path, task)
    rules_text = "\n".join(f"- {rule}" for rule in task.behavior_rules)
    user_prompt = (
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
) -> tuple[SynthesizedTask, str]:
    """Repair a synthesized task using exact failure feedback from local verification."""
    source_context = _build_source_context(repo_path, task)
    edits_summary = "\n".join(
        f"Edit in {e.path}:\nSEARCH:\n{e.search}\nREPLACE:\n{e.replace}\n---"
        for e in previous.edits
    )
    user_prompt = (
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
        "4. Preserve passing tests and only adjust the broken test assertion or implementation line shown in Failure Output.\n"
        "5. instruction_md stays completely consistent with the implementation and tests.\n\n"
        f"{source_context}\n"
    )
    return llm.generate_structured(
        system_prompt=_SYNTH_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=SynthesizedTask,
    )
