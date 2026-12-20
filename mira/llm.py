"""LLM access (Gemini free tier) with a prompt/model registry and call log.

Blueprint: provider-neutral interface; record provider, model, prompt version,
latency, tokens and whether the structured output passed validation. Scores,
IDs, checksums and state changes are always done in code, never by the model.
The API key is sent in a header, never in the URL, and never logged.
"""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .budget import Budget
from .db import Database, insert
from .http import HttpError, request
from .retry import RETRYABLE, ClassifiedError, FailureClass, classify
from .util import new_id, now, sha256_text

API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"


# Gemini is sometimes overloaded or returns broken JSON: ask again, waiting a while. Each try counts to the limit.
RETRY_WAITS = (10.0, 30.0)


class LLMError(ClassifiedError):
    def __init__(self, message: str, failure: FailureClass = FailureClass.VALIDATION):
        super().__init__(failure, message)


@dataclass(frozen=True)
class Prompt:
    prompt_id: str
    version: str
    purpose: str
    template: str
    schema: dict[str, Any] | None = None       # fixed answer format, enforced by the model service

    @property
    def sha256(self) -> str:
        return sha256_text(self.template)

    def render(self, **values: Any) -> str:
        return self.template.format(**values)


class JsonModel(Protocol):
    provider: str
    model: str

    def generate_json(self, prompt: str, *, temperature: float = 0.4,
                      schema: dict[str, Any] | None = None) -> tuple[Any, dict[str, int]]: ...


def extract_json(text: str) -> Any:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError(f"Model did not return valid JSON: {exc}") from exc


class Gemini:
    provider = "gemini"

    def __init__(self, api_key: str, model: str, timeout: float = 90.0):
        if not api_key:
            raise LLMError("Missing Gemini API key.", FailureClass.PERMISSION)
        if not re.fullmatch(r"[a-z0-9.\-]+", model):
            raise LLMError(f"Invalid model name: {model!r}")
        self._key, self.model, self.timeout = api_key, model, timeout

    def generate_json(self, prompt: str, *, temperature: float = 0.4,
                      schema: dict[str, Any] | None = None,
                      images: list[bytes] | None = None) -> tuple[Any, dict[str, int]]:
        parts: list[dict[str, Any]] = [{"text": prompt}]
        for n, raw in enumerate(images or [], 1):          # numbered, so the answer can name them
            parts += [{"text": f"Picture {n}:"},
                      {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(raw).decode()}}]
        body = {"contents": [{"role": "user", "parts": parts}],
                "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"}}
        if schema:
            body["generationConfig"]["responseSchema"] = schema
        try:
            raw = request(f"{API_ROOT}/{self.model}:generateContent", method="POST",
                          headers={"x-goog-api-key": self._key}, json_body=body, timeout=self.timeout,
                          retries=1)                  # ModelGateway does the retrying, with longer waits
        except HttpError as exc:
            if exc.failure is FailureClass.QUOTA_EXHAUSTED:
                raise LLMError("Gemini free-tier daily quota is used up. Mira pauses until it resets.",
                               FailureClass.QUOTA_EXHAUSTED) from exc
            raise
        data = json.loads(raw.decode("utf-8"))
        usage = data.get("usageMetadata", {})
        tokens = {"input": int(usage.get("promptTokenCount", 0)), "output": int(usage.get("candidatesTokenCount", 0))}
        try:
            text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError) as exc:
            reason = data.get("promptFeedback", {}).get("blockReason", "no candidates")
            raise LLMError(f"Gemini returned no text ({reason}).", FailureClass.POLICY) from exc
        return extract_json(text), tokens


class ModelGateway:
    """Runs registered prompts, validates the JSON shape and logs every call."""

    def __init__(self, db: Database, model: JsonModel, budget: Budget | None = None,
                 sleep: Callable[[float], None] = time.sleep, fallback: JsonModel | None = None):
        self.db, self.model, self.budget, self.sleep, self.fallback = db, model, budget, sleep, fallback

    def register(self, prompt: Prompt) -> None:
        with self.db.tx() as con:
            row = con.execute("SELECT sha256 FROM orchestrator_prompts WHERE prompt_id = ? AND version = ?",
                              (prompt.prompt_id, prompt.version)).fetchone()
            if row and row["sha256"] != prompt.sha256:
                raise RuntimeError(f"Prompt {prompt.prompt_id} {prompt.version} changed without a new version.")
            if not row:
                insert(con, "orchestrator_prompts", {"prompt_id": prompt.prompt_id, "version": prompt.version,
                       "sha256": prompt.sha256, "purpose": prompt.purpose, "created_at": now()})

    def run(self, prompt: Prompt, *, workflow_id: str | None = None, temperature: float = 0.4,
            validate: Callable[[Any], Any] = lambda x: x, **values: Any) -> Any:
        self.register(prompt)
        model = self.model
        for wait in (*RETRY_WAITS, None):
            try:
                return self._once(model, prompt, workflow_id, temperature, validate, values)
            except Exception as exc:
                # Worth another try: the service is busy, or the answer itself was unusable.
                if classify(exc) not in RETRYABLE and not isinstance(exc, LLMError) \
                        or classify(exc) in (FailureClass.PERMISSION, FailureClass.POLICY,
                                             FailureClass.QUOTA_EXHAUSTED):
                    raise
                if wait is None:
                    exc.already_retried = True          # so the orchestrator doesn't multiply the tries
                    raise
                if self.fallback and classify(exc) is FailureClass.TRANSIENT:      # busy: try the other model
                    model = self.fallback if model is self.model else self.model
                self.sleep(max(wait, getattr(exc, "retry_after", None) or 0.0))

    def _once(self, model: JsonModel, prompt: Prompt, workflow_id: str | None, temperature: float,
              validate: Callable[[Any], Any], values: dict[str, Any]) -> Any:
        # Reserve before the call (raises if paused or over the daily ceiling); record after.
        reservation = self.budget.reserve(model.provider, prompt.prompt_id, workflow_id=workflow_id) \
            if self.budget else None
        started = time.monotonic()
        outcome, validated, tokens = "ERROR", False, {"input": 0, "output": 0}
        try:
            extra = {"schema": prompt.schema} if prompt.schema else {}
            raw, tokens = model.generate_json(prompt.render(**values), temperature=temperature, **extra)
            outcome = "OK"
            result = validate(raw)
            validated = True
            return result
        except ClassifiedError as exc:
            if outcome == "OK":
                outcome = "INVALID_OUTPUT"
            elif exc.failure is FailureClass.QUOTA_EXHAUSTED and self.budget:
                self.budget.pause_provider(model.provider, 12, "free-tier quota used up")
            raise
        finally:
            if reservation:
                self.budget.record(reservation)     # a sent request counts, even if it failed
            with self.db.tx() as con:
                insert(con, "orchestrator_model_calls", {
                    "call_id": new_id(), "provider": model.provider, "model": model.model,
                    "prompt_id": prompt.prompt_id, "prompt_version": prompt.version, "workflow_id": workflow_id,
                    "latency_ms": int((time.monotonic() - started) * 1000), "input_tokens": tokens["input"],
                    "output_tokens": tokens["output"], "outcome": outcome, "validated": int(validated),
                    "created_at": now()})
