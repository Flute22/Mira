"""Small HTTP helper with timeouts and retries (standard library only)."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

log = logging.getLogger(__name__)

USER_AGENT = "mira-bot/0.1 (+https://github.com)"
RETRY_STATUSES = {429, 500, 502, 503, 504}


class HttpError(RuntimeError):
    def __init__(self, status: int | None, message: str):
        super().__init__(f"HTTP {status}: {message}" if status else message)
        self.status = status


def request(
    url: str,
    *,
    method: str = "GET",
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    timeout: float = 30.0,
    retries: int = 3,
    backoff: float = 2.0,
) -> bytes:
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
    data = None
    hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")

    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            body = exc.read()[:500].decode("utf-8", "replace")
            last_error = HttpError(exc.code, body)
            if exc.code not in RETRY_STATUSES:
                raise last_error from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = HttpError(None, str(exc))
        if attempt < retries:
            wait = backoff ** attempt
            # Never log the URL query: it may carry an API key.
            log.warning("Request failed (attempt %d/%d), retrying in %.0fs", attempt, retries, wait)
            time.sleep(wait)
    assert last_error is not None
    raise last_error


def get_json(url: str, **kwargs: Any) -> Any:
    return json.loads(request(url, **kwargs).decode("utf-8"))
