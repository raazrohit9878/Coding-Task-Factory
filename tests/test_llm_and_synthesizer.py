"""Mocked unit tests for llm.py (retries, cooldown, fallback) and synthesizer.py."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors as genai_errors
from pydantic import BaseModel, ValidationError

from task_factory import llm as llm_mod
from task_factory.planner import PlannedTask
from task_factory.synthesizer import (
    FileEdit,
    SynthesizedTask,
    _build_source_context,
    repair_task,
    synthesize_task,
)


class _DummySchema(BaseModel):
    answer: str


class _FakeModelsAPI:
    """Fake ``client.models`` yielding scripted responses or raising exceptions."""

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
        self.calls.append({"model": model, "contents": contents})
        if not self._script:
            raise AssertionError("Unexpected extra generate_content call")
        outcome = self._script.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _make_fake_client(monkeypatch: pytest.MonkeyPatch, script: list[Any], **client_kwargs: Any) -> tuple[llm_mod.GeminiClient, _FakeModelsAPI]:
    fake_models = _FakeModelsAPI(script)
    fake_sdk = SimpleNamespace(models=fake_models)
    monkeypatch.setattr(llm_mod.genai, "Client", lambda **kwargs: fake_sdk)
    monkeypatch.setattr(llm_mod.time, "sleep", lambda _: None)
    client = llm_mod.GeminiClient(["gemini-a", "gemini-b"], api_key="test-key", **client_kwargs)
    return client, fake_models


def test_gemini_client_retries_transient_error_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Transient ValueError retries on the same model before falling back."""
    script = [
        ValueError("malformed json"),
        SimpleNamespace(parsed=_DummySchema(answer="ok"), text=None),
    ]
    client, fake_models = _make_fake_client(monkeypatch, script)

    parsed, used_model = client.generate_structured(
        system_prompt="sys",
        user_prompt="usr",
        schema=_DummySchema,
        max_retries_per_model=2,
    )
    assert parsed.answer == "ok"
    assert used_model == "gemini-a"
    assert len(fake_models.calls) == 2
    assert len(client.call_history) == 2
    assert client.call_history[0]["success"] is False
    assert client.call_history[1]["success"] is True
    assert client.call_history[1]["fallback_used"] is False


def test_gemini_client_429_sets_cooldown_and_logs_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP 429 on model A puts it in cooldown, switches to model B, and logs fallback provenance."""
    err_429 = genai_errors.APIError(429, {"error": {"message": "quota exceeded"}}, None)
    script = [
        err_429,
        SimpleNamespace(parsed=None, text='{"answer": "from-b"}'),
        SimpleNamespace(parsed=_DummySchema(answer="second-call-direct-b"), text=None),
    ]
    client, fake_models = _make_fake_client(monkeypatch, script)

    first, model_1 = client.generate_structured(
        system_prompt="sys",
        user_prompt="usr",
        schema=_DummySchema,
        max_retries_per_model=3,
    )
    assert first.answer == "from-b"
    assert model_1 == "gemini-b"
    assert client.call_history[-1]["fallback_used"] is True
    assert client.call_history[-1]["fallback_from"] == "gemini-a"

    # Subsequent call respects cooldown on gemini-a and hits gemini-b first.
    second, model_2 = client.generate_structured(
        system_prompt="sys",
        user_prompt="usr",
        schema=_DummySchema,
    )
    assert second.answer == "second-call-direct-b"
    assert model_2 == "gemini-b"
    assert [c["model"] for c in fake_models.calls] == ["gemini-a", "gemini-b", "gemini-b"]


def test_gemini_client_503_cooldown_after_exhausted_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP 503 retries max_retries_per_model times, records cooldown, then falls back or raises."""
    err_503 = genai_errors.APIError(503, {"error": {"message": "unavailable"}}, None)
    client, _ = _make_fake_client(monkeypatch, [err_503, err_503], allow_fallback=False)

    with pytest.raises(llm_mod.LLMGenerationError, match="allow_fallback=False"):
        client.generate_structured(
            system_prompt="sys",
            user_prompt="usr",
            schema=_DummySchema,
            max_retries_per_model=2,
        )
    assert "gemini-a" in client._cooldown_until


def test_synthesizer_structured_parsing_malformed_output_and_repair(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """synthesizer parses JSON structured output, fails cleanly on malformed JSON, and builds repair prompts."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("from .core import run\n__all__ = ['run']\n", encoding="utf-8")
    (tmp_path / "pkg" / "core.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_core.py").write_text("from pkg import run\n\ndef test_run():\n    assert run() == 1\n", encoding="utf-8")

    task = PlannedTask(
        task_slug="core_mode_flag",
        title="Add mode flag",
        subsystem="core",
        difficulty="easy",
        feature_summary="Add optional mode parameter to run().",
        target_files=["pkg/core.py"],
        reference_test_files=["tests/test_core.py"],
        behavior_rules=["run(mode='fast') returns 2"],
        novelty_rationale="Distinguishes CLI mode behavior.",
    )

    ctx = _build_source_context(tmp_path, task)
    assert "PACKAGE TOP-LEVEL EXPORTS (pkg/__init__.py)" in ctx
    assert "TARGET FILE: pkg/core.py" in ctx

    # 1. Malformed JSON response raises LLMGenerationError after retries.
    bad_json_resp = SimpleNamespace(parsed=None, text="{not valid json")
    client_bad, _ = _make_fake_client(monkeypatch, [bad_json_resp, bad_json_resp], allow_fallback=False)
    with pytest.raises(llm_mod.LLMGenerationError):
        synthesize_task(client_bad, tmp_path, task)

    # Confirm pydantic validation error specifically raises ValidationError on raw JSON parse.
    with pytest.raises(ValidationError):
        SynthesizedTask.model_validate_json('{"instruction_md": "incomplete"}')

    # 2. Valid structured JSON string response succeeds & repair_task includes failure details.
    valid_payload = SynthesizedTask(
        instruction_md="Add optional `mode` parameter.",
        edits=[
            FileEdit(
                path="pkg/core.py",
                search="def run() -> int:\n    return 1",
                replace="def run(mode: str = 'std') -> int:\n    return 2 if mode == 'fast' else 1",
            )
        ],
        test_code="from pkg import run\n\ndef test_fast():\n    assert run(mode='fast') == 2\n",
    )
    ok_resp = SimpleNamespace(parsed=None, text=valid_payload.model_dump_json())
    repair_resp = SimpleNamespace(parsed=valid_payload, text=None)
    client_ok, fake_models = _make_fake_client(monkeypatch, [ok_resp, repair_resp])

    synth, model_used = synthesize_task(client_ok, tmp_path, task)
    assert model_used == "gemini-a"
    assert synth.edits[0].path == "pkg/core.py"

    repaired, _ = repair_task(
        client_ok,
        tmp_path,
        task,
        synth,
        failure_stage="regression",
        failure_output="AssertionError: expected 1",
    )
    assert repaired.instruction_md == valid_payload.instruction_md
    assert "Failure Stage: regression" in fake_models.calls[-1]["contents"]
