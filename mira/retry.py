"""Failure classes and retry policy (blueprint: error handling and recovery).

- Retry only transient failures; honour Retry-After.
- Bounded exponential backoff with full jitter, capped.
- Never retry auth, permission, policy or validation failures.
- An ambiguous external side effect (e.g. a publish that may have happened)
  is never retried blindly: it must be reconciled first.
"""

from __future__ import annotations

import enum
import logging
import random
import time
from dataclasses import dataclass
from typing import Callable, TypeVar

log = logging.getLogger(__name__)
T = TypeVar("T")


class FailureClass(str, enum.Enum):
    TRANSIENT = "TRANSIENT"
    RATE_LIMITED = "RATE_LIMITED"          # transient, but the provider asked us to wait
    QUOTA_EXHAUSTED = "QUOTA_EXHAUSTED"    # pause this provider until the quota resets
    PERMANENT = "PERMANENT"
    POLICY = "POLICY"
    PERMISSION = "PERMISSION"
    VALIDATION = "VALIDATION"
    AMBIGUOUS_SIDE_EFFECT = "AMBIGUOUS_SIDE_EFFECT"


RETRYABLE = {FailureClass.TRANSIENT, FailureClass.RATE_LIMITED}


class ClassifiedError(RuntimeError):
    """An error that carries its failure class (and optional Retry-After seconds)."""

    def __init__(self, failure: FailureClass, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.failure = failure
        self.retry_after = retry_after


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_seconds: float = 1.0
    cap_seconds: float = 900.0          # 15 minutes (blueprint delivery cap)

    def delay(self, attempt: int, retry_after: float | None = None, rng: random.Random | None = None) -> float:
        """Seconds to wait before attempt `attempt + 1` (attempt counts from 1)."""
        if retry_after is not None:
            return min(max(retry_after, 0.0), self.cap_seconds)
        ceiling = min(self.cap_seconds, self.base_seconds * (2 ** (attempt - 1)))
        return (rng or random).uniform(0, ceiling)          # full jitter


HTTP_POLICY = RetryPolicy(max_attempts=4, base_seconds=2.0, cap_seconds=60.0)
DELIVERY_POLICY = RetryPolicy(max_attempts=5, base_seconds=1.0, cap_seconds=900.0)


def classify_status(status: int | None, body: str = "") -> FailureClass:
    if status is None:
        return FailureClass.TRANSIENT                      # network error / timeout
    if status == 429:
        text = body.lower()
        if "quota" in text or "exhaust" in text or "per day" in text:
            return FailureClass.QUOTA_EXHAUSTED
        return FailureClass.RATE_LIMITED
    if status in (408, 500, 502, 503, 504):
        return FailureClass.TRANSIENT
    if status in (401, 403):
        return FailureClass.PERMISSION
    if status in (400, 404, 409, 413, 415, 422):
        return FailureClass.VALIDATION
    return FailureClass.PERMANENT


def classify(exc: BaseException) -> FailureClass:
    if isinstance(exc, ClassifiedError):
        return exc.failure
    if isinstance(exc, PermissionError):
        return FailureClass.PERMISSION
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return FailureClass.VALIDATION
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return FailureClass.TRANSIENT
    return FailureClass.PERMANENT


def call_with_retry(fn: Callable[[], T], policy: RetryPolicy = HTTP_POLICY, *, what: str = "call",
                    sleep: Callable[[float], None] = time.sleep) -> T:
    attempt = 1
    while True:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - classified below
            failure = classify(exc)
            if failure not in RETRYABLE or attempt >= policy.max_attempts:
                raise
            wait = policy.delay(attempt, getattr(exc, "retry_after", None))
            if wait >= policy.cap_seconds and failure is FailureClass.RATE_LIMITED:
                raise           # the provider wants a long pause: let the caller pause it
            log.warning("%s failed (%s, attempt %d/%d), retrying in %.1fs",
                        what, failure.value, attempt, policy.max_attempts, wait)
            sleep(wait)
            attempt += 1
