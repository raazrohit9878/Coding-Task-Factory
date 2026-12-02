"""Gemini LLM client with structured JSON output, retries, and model fallback."""

from __future__ import annotations

import os
import time
from typing import TypeVar

from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMGenerationError(RuntimeError):
    """Raised when all models and retries fail to produce a valid response."""


class GeminiClient:
    """Thin resilient wrapper over ``google-genai`` with structured schema output."""

    def __init__(
        self,
        model_chain: list[str],
        *,
        api_key: str | None = None,
        timeout_ms: int = 60_000,
        temperature: float = 0.2,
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
        self.call_history: list[dict[str, str | float | bool]] = []
        self._cooldown_until: dict[str, float] = {}

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        max_retries_per_model: int = 3,
    ) -> tuple[T, str]:
        """Generate a Pydantic-validated JSON response using the model fallback chain.

        Returns:
            Tuple of ``(parsed_model, model_name_used)``.
        """
        last_error: Exception | None = None
        now = time.monotonic()
        active_models = [
            m for m in self.model_chain if self._cooldown_until.get(m, 0.0) <= now
        ] or list(self.model_chain)

        for model_name in active_models:
            for attempt in range(1, max_retries_per_model + 1):
                started = time.perf_counter()
                print(
                    f"    [LLM] Calling {model_name} ({schema.__name__}, attempt {attempt})...",
                    flush=True,
                )
                try:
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
                        parsed = (
                            response.parsed
                            if isinstance(response.parsed, schema)
                            else schema.model_validate(response.parsed)
                        )
                    elif response.text:
                        parsed = schema.model_validate_json(response.text)
                    else:
                        raise ValueError("Empty response returned by Gemini API.")

                    elapsed = round(time.perf_counter() - started, 3)
                    print(f"    [LLM] {model_name} succeeded in {elapsed}s.", flush=True)
                    self.call_history.append(
                        {
                            "model": model_name,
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
                    print(
                        f"    [LLM] {model_name} failed in {elapsed}s: {str(exc)[:120]}",
                        flush=True,
                    )
                    self.call_history.append(
                        {
                            "model": model_name,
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
            f"All Gemini models failed for schema {schema.__name__}: {last_error}"
        ) from last_error
