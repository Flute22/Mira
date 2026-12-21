"""Apify client for Agent 1: Reddit and YouTube search through Apify's free monthly credit.

The token comes only from the APIFY_TOKEN environment variable (a GitHub Secret in the cloud),
is sent in the Authorization header (never in the URL), and is never logged.

Every run is small and capped, so Mira stays inside Apify's free credit:
- `maxItems` and a per-run `maxTotalChargeUsd` ceiling on Apify's side,
- a daily run limit in Mira's budget (settings: daily_limits.apify),
- settings validation that refuses limits which could add up past the free credit in a month.
A synchronous run is never retried automatically: a retry would start (and charge) a second run.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any

from .http import HttpError, request
from .retry import ClassifiedError, FailureClass

log = logging.getLogger(__name__)

API_ROOT = "https://api.apify.com/v2/actors"
# Actors checked in the Apify Store on 19 Dec 2026: official Apify / Apify-maintained, pay per result.
REDDIT_ACTOR = "apify~reddit-scraper"          # ~$0.004 per post + ~$0.002 start (free tier prices)
YOUTUBE_ACTOR = "streamers~youtube-scraper"    # ~$0.004 per video (free tier price)
RUN_TIMEOUT_SECONDS = 120                      # Apify's sync endpoint stops waiting at 300 s
FLAG = "FOUND_VIA_APIFY"


@dataclass(frozen=True)
class ApifyLimits:
    max_items: int = 8
    max_usd_per_run: float = 0.04


def _token(env: dict[str, Any]) -> str:
    token = (env.get("APIFY_TOKEN") or "").strip()
    if not token:
        raise ClassifiedError(FailureClass.PERMISSION, "APIFY_TOKEN is not set.")
    if not re.fullmatch(r"[A-Za-z0-9_\-]{10,200}", token):
        raise ClassifiedError(FailureClass.VALIDATION, "APIFY_TOKEN does not look like an Apify API token.")
    return token


MONTHLY_CAP_USD = 4.50          # Apify's free plan gives $5 a month; Mira stops at $4.50
LIMITS_URL = "https://api.apify.com/v2/users/me/limits"
_spend: dict[str, Any] = {}


def month_spend(env: dict[str, Any], runs: int, per_run: float, call: Any = None) -> tuple[float, str]:
    """This month's Apify use in dollars, and where the number came from. Apify's own usage API first
    (cached for 30 minutes); if that can't be read, Mira's own count of runs this month x the per-run cap."""
    import time
    if _spend and time.time() - _spend["at"] < 1800:
        return _spend["usd"], _spend["from"]
    try:
        raw = (call or request)(LIMITS_URL, headers={"Authorization": f"Bearer {_token(env)}"}, timeout=20, retries=1)
        usd = float(json.loads(raw.decode("utf-8"))["data"]["current"]["monthlyUsageUsd"])
        where = "Apify's usage page"
    except Exception as exc:  # noqa: BLE001 - fall back to Mira's own count, which over-counts (safe side)
        log.info("Couldn't read Apify usage, counting runs instead: %s", type(exc).__name__)
        usd, where = runs * per_run, f"Mira's count ({runs} run{'s' if runs != 1 else ''} this month)"
    _spend.update(usd=usd, at=time.time(), **{"from": where})
    return usd, where


def run_actor(env: dict[str, Any], actor: str, actor_input: dict[str, Any], limits: ApifyLimits) -> list[dict]:
    """Run one Actor synchronously and return its dataset items (at most `limits.max_items`)."""
    if not re.fullmatch(r"[a-z0-9\-_.]+~[a-z0-9\-_.]+", actor):
        raise ClassifiedError(FailureClass.VALIDATION, f"Bad Apify Actor name: {actor!r}")
    token = _token(env)
    params = {"timeout": str(RUN_TIMEOUT_SECONDS), "maxItems": str(limits.max_items),
              "maxTotalChargeUsd": f"{limits.max_usd_per_run:.2f}", "format": "json", "clean": "1",
              "limit": str(limits.max_items)}
    try:
        raw = request(f"{API_ROOT}/{urllib.parse.quote(actor, safe='~')}/run-sync-get-dataset-items",
                      method="POST", params=params, json_body=actor_input,
                      headers={"Authorization": f"Bearer {token}"},
                      timeout=RUN_TIMEOUT_SECONDS + 30, retries=1)
    except HttpError as exc:
        if exc.status == 401:
            raise ClassifiedError(FailureClass.PERMISSION, "Apify refused APIFY_TOKEN (wrong or revoked).") from exc
        if exc.status == 402:
            raise ClassifiedError(FailureClass.QUOTA_EXHAUSTED,
                                  "Apify's free monthly credit is used up; Mira pauses Apify until it resets.") from exc
        if exc.status == 408:
            raise ClassifiedError(FailureClass.TRANSIENT, "The Apify run took too long.") from exc
        raise
    try:
        items = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ClassifiedError(FailureClass.PERMANENT, "Apify returned something that is not JSON.") from exc
    if not isinstance(items, list):
        raise ClassifiedError(FailureClass.PERMANENT, "Apify returned an unexpected answer.")
    rows = [i for i in items if isinstance(i, dict)][: limits.max_items]
    log.info("Apify %s: %d item(s), capped at %d items and $%.2f", actor, len(rows), limits.max_items,
             limits.max_usd_per_run)
    return rows


def reddit_input(query: str, limits: ApifyLimits) -> dict[str, Any]:
    return {"scrapeMode": "posts", "searchQueries": [query[:200]], "searchSort": "new", "searchTimeFilter": "day",
            "maxSearchResultsPerQuery": limits.max_items, "includeNsfw": False}


def youtube_input(query: str, limits: ApifyLimits) -> dict[str, Any]:
    return {"searchQueries": [query[:200]], "maxResults": limits.max_items, "maxResultsShorts": 0,
            "maxResultStreams": 0, "dateFilter": "today", "sortingOrder": "date",
            "transcriptionAndSubtitle": "NONE", "aiVideoDescription": False, "aiVideoSummary": False}
