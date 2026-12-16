from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from src.llm.deterministic import DeterministicLLM

_DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
_SYSTEM_INSTRUCTION = (
    "متن فارسی داده‌شده را بدون افزودن اطلاعات جدید، کوتاه، دقیق و آمادهٔ انتشار خلاصه کن. "
    "فقط متن خلاصه‌شده را برگردان."
)


class GeminiLLMClient:
    """Optional online LLM client using Gemini REST API via environment variables."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        resolved_key = (
            api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
        ).strip()
        if not resolved_key:
            raise ValueError(
                "GEMINI_API_KEY environment variable must be set when using --llm real."
            )

        resolved_model = (
            model if model is not None else os.environ.get("GEMINI_MODEL", _DEFAULT_GEMINI_MODEL)
        ).strip()
        self._api_key = resolved_key
        self._model = resolved_model or _DEFAULT_GEMINI_MODEL
        self._timeout_seconds = timeout_seconds

    @property
    def model(self) -> str:
        return self._model

    def summarize_for_post(self, text: str, max_chars: int = 320) -> str:
        """Summarize cleaned text via Gemini API while enforcing ``max_chars``."""
        cleaned = text.strip()
        if not cleaned or max_chars <= 0:
            return ""
        if len(cleaned) <= max_chars:
            return cleaned

        endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self._model}:generateContent"
        )
        max_tokens = max(64, min(512, max_chars))
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": _SYSTEM_INSTRUCTION}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": (
                                f"این متن را حداکثر در {max_chars} کاراکتر خلاصه کن:\n\n{cleaned}"
                            )
                        }
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": max_tokens,
            },
        }
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            endpoint,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "x-goog-api-key": self._api_key,
            },
        )

        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
                raw_response = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise RuntimeError(
                f"Gemini API request failed with HTTP status {exc.code}."
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Gemini API network error: {exc.reason}") from exc

        parsed = json.loads(raw_response)
        extracted = self._extract_text(parsed)
        if not extracted:
            raise RuntimeError("Gemini API returned an empty summary response.")

        if len(extracted) > max_chars:
            return DeterministicLLM().summarize_for_post(extracted, max_chars=max_chars)
        return extracted

    @staticmethod
    def _extract_text(payload: dict[str, Any]) -> str:
        candidates = payload.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            return ""
        content = candidates[0].get("content")
        if not isinstance(content, dict):
            return ""
        parts = content.get("parts")
        if not isinstance(parts, list):
            return ""
        chunks = [
            part["text"].strip()
            for part in parts
            if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"].strip()
        ]
        return " ".join(chunks).strip()
