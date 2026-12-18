"""Gemini API client (REST, free tier). The key is sent in a header, never in the URL."""

from __future__ import annotations

import json
import re
from typing import Any

from .http import HttpError, request

API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"


class LLMError(RuntimeError):
    pass


def _extract_json(text: str) -> Any:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError(f"Model did not return valid JSON: {exc}") from exc


class Gemini:
    def __init__(self, api_key: str, model: str, timeout: float = 60.0):
        if not api_key:
            raise LLMError("Missing Gemini API key.")
        if not re.fullmatch(r"[a-z0-9.\-]+", model):
            raise LLMError(f"Invalid model name: {model!r}")
        self._key = api_key
        self.model = model
        self.timeout = timeout

    def generate_json(self, prompt: str, *, temperature: float = 0.4) -> Any:
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
            },
        }
        try:
            raw = request(
                f"{API_ROOT}/{self.model}:generateContent",
                method="POST",
                headers={"x-goog-api-key": self._key},
                json_body=body,
                timeout=self.timeout,
            )
        except HttpError as exc:
            if exc.status == 429:
                raise LLMError("Gemini free-tier limit reached. Try again later.") from exc
            raise LLMError(f"Gemini request failed: {exc}") from exc

        data = json.loads(raw.decode("utf-8"))
        try:
            text = "".join(
                part.get("text", "")
                for part in data["candidates"][0]["content"]["parts"]
            )
        except (KeyError, IndexError) as exc:
            reason = data.get("promptFeedback", {}).get("blockReason", "no candidates")
            raise LLMError(f"Gemini returned no text ({reason}).") from exc
        return _extract_json(text)
