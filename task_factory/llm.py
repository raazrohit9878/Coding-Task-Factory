"""Gemini LLM client with structured JSON output, explicit model pinning, retries, and fallback logging."""

from __future__ import annotations

import os
import time
from typing import Any, TypeVar

from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMGenerationError(RuntimeError):
    """Raised when pinned or fallback models fail to produce a valid response."""


def pick_distinct_model(exclude_model: str, candidates: list[str]) -> list[str]:
    """Order ``candidates`` so models distinct from ``exclude_model`` come first."""
    distinct = [m for m in candidates if m != exclude_model]
    if distinct:
        return distinct
    return list(candidates)


class GeminiClient:
    """Resilient wrapper over ``google-genai`` with strict schema output and provenance tracking."""

    def __init__(
        self,
        model_chain: list[str],
        *,
        api_key: str | None = None,
        timeout_ms: int = 60_000,
        temperature: float = 0.2,
        pinned_model: str | None = None,
        allow_fallback: bool = True,
    ) -> None:
        load_dotenv()
        resolved_key = api_key or os.getenv("GEMINI_API_KEY")
        if not resolved_key:
            raise ValueError(
                "GEMINI_API_KEY is not set. Export it or place it in .env."
            )
        self._client = genai.Client(
            api_key=resolved_key,
            http_options=types.HttpOptions(timeout=timeout_ms),
        )
        self.model_chain = list(model_chain)
        self.temperature = temperature
        self.pinned_model = pinned_model
        self.allow_fallback = allow_fallback
        self.call_history: list[dict[str, Any]] = []
        self._cooldown_until: dict[str, float] = {}

    def _invoke_model(
        self,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
    ) -> T:
        response = self._client.models.generate_content(
            model=model_name,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=self.temperature,
                response_mime_type="application/json",
                response_schema=schema,
            ),
        )
        if response.parsed is not None:
            return (
                response.parsed
                if isinstance(response.parsed, schema)
                else schema.model_validate(response.parsed)
            )
        if response.text:
            return schema.model_validate_json(response.text)
        raise ValueError("Empty response returned by Gemini API.")

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        max_retries_per_model: int = 3,
        preferred_model: str | None = None,
        allow_fallback: bool | None = None,
    ) -> tuple[T, str]:
        """Generate a Pydantic-validated JSON response with explicit model pinning/fallback."""
        can_fallback = self.allow_fallback if allow_fallback is None else allow_fallback
        requested = preferred_model or self.pinned_model or (self.model_chain[0] if self.model_chain else "")
        if not requested:
            raise LLMGenerationError("No Gemini model configured.")

        if not can_fallback:
            candidate_models = [requested]
        else:
            now = time.monotonic()
            ordered = [requested] + [m for m in self.model_chain if m != requested]
            candidate_models = [m for m in ordered if self._cooldown_until.get(m, 0.0) <= now] or ordered

        last_error: Exception | None = None
        for idx, model_name in enumerate(candidate_models):
            is_fallback = idx > 0 or (model_name != requested)
            if is_fallback:
                print(
                    f"    [LLM] FALLBACK: requested={requested} -> trying={model_name}",
                    flush=True,
                )
            for attempt in range(1, max_retries_per_model + 1):
                started = time.perf_counter()
                print(
                    f"    [LLM] Calling {model_name} ({schema.__name__}, attempt {attempt})...",
                    flush=True,
                )
                try:
                    parsed = self._invoke_model(model_name, system_prompt, user_prompt, schema)
                    elapsed = round(time.perf_counter() - started, 3)
                    self.call_history.append(
                        {
                            "requested_model": requested,
                            "model": model_name,
                            "fallback_used": model_name != requested,
                            "fallback_from": requested if model_name != requested else None,
                            "schema": schema.__name__,
                            "attempt": attempt,
                            "elapsed_sec": elapsed,
                            "success": True,
                        }
                    )
                    return parsed, model_name
                except Exception as exc:
                    last_error = exc
                    elapsed = round(time.perf_counter() - started, 3)
                    self.call_history.append(
                        {
                            "requested_model": requested,
                            "model": model_name,
                            "fallback_used": model_name != requested,
                            "fallback_from": requested if model_name != requested else None,
                            "schema": schema.__name__,
                            "attempt": attempt,
                            "elapsed_sec": elapsed,
                            "success": False,
                            "error": str(exc)[:240],
                        }
                    )
                    status_code = getattr(exc, "code", None)
                    if isinstance(exc, genai_errors.APIError) and status_code in (400, 404, 429):
                        self._cooldown_until[model_name] = time.monotonic() + 3600.0
                        break
                    if attempt < max_retries_per_model:
                        time.sleep(min(3.0 * attempt, 9.0))
                    elif isinstance(exc, genai_errors.APIError) and status_code in (503, 504):
                        self._cooldown_until[model_name] = time.monotonic() + 45.0

        raise LLMGenerationError(
            f"All Gemini models failed for schema {schema.__name__} (requested={requested}, allow_fallback={can_fallback}): {last_error}"
        ) from last_error
