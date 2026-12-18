"""Small HTTP helper: timeouts, size limits, classified errors and retries (standard library only)."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from email.utils import parsedate_to_datetime
from typing import Any

from . import __version__
from .retry import HTTP_POLICY, ClassifiedError, FailureClass, RetryPolicy, call_with_retry, classify_status
from .util import utc_now

USER_AGENT = f"mira-bot/{__version__} (+https://github.com/Flute22/Mira)"
MAX_RESPONSE_BYTES = 25_000_000


class HttpError(ClassifiedError):
    def __init__(self, status: int | None, message: str, retry_after: float | None = None, body: str = ""):
        super().__init__(classify_status(status, body), f"HTTP {status}: {message}" if status else message,
                         retry_after)
        self.status = status


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        try:
            return max((parsedate_to_datetime(value) - utc_now()).total_seconds(), 0.0)
        except (TypeError, ValueError):
            return None


def _once(req: urllib.request.Request, timeout: float, limit: int) -> bytes:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(limit + 1)
            if len(data) > limit:
                raise ClassifiedError(FailureClass.VALIDATION, "Response too large")
            return data
    except urllib.error.HTTPError as exc:
        body = exc.read(2000).decode("utf-8", "replace")
        # Never put the URL in the message: a query string may carry a key.
        raise HttpError(exc.code, body[:300], _retry_after(exc.headers.get("Retry-After")), body) from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise HttpError(None, f"network error: {getattr(exc, 'reason', exc)}") from exc


def request(url: str, *, method: str = "GET", params: dict[str, Any] | None = None,
            headers: dict[str, str] | None = None, json_body: Any = None, data: bytes | None = None,
            timeout: float = 30.0, policy: RetryPolicy = HTTP_POLICY, retries: int | None = None,
            limit: int = MAX_RESPONSE_BYTES) -> bytes:
    if not url.startswith("https://"):
        raise ClassifiedError(FailureClass.POLICY, "Only https:// addresses are allowed.")
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
    hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    if retries is not None:
        policy = RetryPolicy(max_attempts=retries, base_seconds=policy.base_seconds, cap_seconds=policy.cap_seconds)
    host = urllib.parse.urlparse(url).netloc
    return call_with_retry(
        lambda: _once(urllib.request.Request(url, data=data, headers=hdrs, method=method), timeout, limit),
        policy, what=f"{method} {host}")


def get_json(url: str, **kwargs: Any) -> Any:
    return json.loads(request(url, **kwargs).decode("utf-8"))
