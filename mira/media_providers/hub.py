"""Searches every source at once; one source failing never stops the others.

Rate limiting and caching live in each provider; the hub adds availability tracking (a source that keeps failing is
skipped for a while and tried again later), de-duplication across sources, and the rights and authenticity checks.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from ..util import now
from .archives import InternetArchiveProvider, OpenverseProvider
from .base import Authenticity, MediaItem, Provider, Rights, REVIEW
from .official import EuropeanaProvider, LocProvider, MetProvider, NasaProvider, SmithsonianProvider, WikimediaProvider

log = logging.getLogger(__name__)
ORDER = ("nasa", "smithsonian", "met", "loc", "europeana", "wikimedia", "internet_archive", "openverse")


def default_providers(keys: dict[str, str | None] | None = None, fetch: Callable | None = None,
                      cache_dir: Path | None = None, sleep: Callable[[float], None] = time.sleep) -> list[Provider]:
    keys = keys or {}
    classes = {"nasa": NasaProvider, "smithsonian": SmithsonianProvider, "met": MetProvider, "loc": LocProvider,
               "europeana": EuropeanaProvider, "wikimedia": WikimediaProvider,
               "internet_archive": InternetArchiveProvider, "openverse": OpenverseProvider}
    return [classes[n](fetch=fetch, cache_dir=cache_dir, key=keys.get(n), sleep=sleep) for n in ORDER]


def _short(exc: Exception) -> str:
    """A readable reason, without page markup or anything that looks like a key."""
    text = str(exc)
    if "<html" in text.lower() or "<!doctype" in text.lower():
        return "blocked by a bot-check page" + (" (HTTP 403)" if "403" in text else "")
    return re.sub(r"(key|token)=[^&\s]+", r"\1=...", text)[:160]


def _norm_title(t: str) -> str:
    return re.sub(r"\W+", " ", t.lower()).strip()


class MediaHub:
    def __init__(self, providers: list[Provider] | None = None, *, cache_dir: Path | None = None,
                 down_after: int = 3, cooldown: float = 600.0, clock: Callable[[], float] = time.time,
                 fetch: Callable | None = None, keys: dict[str, str | None] | None = None):
        self.providers = {p.name: p for p in (providers if providers is not None else
                                              default_providers(keys, fetch, cache_dir))}
        self.down_after, self.cooldown, self.clock = down_after, cooldown, clock
        self.health: dict[str, dict[str, Any]] = {n: {"state": "UNTRIED", "failures": 0, "last_error": None,
                                                      "last_ok_at": None, "skip_until": 0.0} for n in self.providers}
        self._lock = threading.Lock()
        for p in self.providers.values():
            if isinstance(p, OpenverseProvider):
                p.resolver = self.resolve

    # ---- availability
    def _ok(self, name: str) -> None:
        with self._lock:
            self.health[name].update(state="OK", failures=0, last_ok_at=now(), skip_until=0.0)

    def _failed(self, name: str, exc: Exception) -> None:
        with self._lock:
            h = self.health[name]
            h["failures"] += 1
            h["last_error"] = _short(exc)
            if h["failures"] >= self.down_after:
                h.update(state="DOWN", skip_until=self.clock() + self.cooldown)
            else:
                h["state"] = "DEGRADED"
        log.warning("Media source %s failed: %s", name, _short(exc))

    def usable(self, name: str) -> bool:
        return self.clock() >= self.health[name]["skip_until"]

    def status(self) -> dict[str, dict[str, Any]]:
        return {n: {k: v for k, v in h.items() if k != "skip_until"} | {"skipped": not self.usable(n)}
                for n, h in self.health.items()}

    # ---- searching
    def search(self, queries: list[str], media_type: str | None = None, per_provider: int = 5,
               only: list[str] | None = None) -> tuple[list[MediaItem], dict[str, str]]:
        """(items, errors by source). Items from all sources, de-duplicated, official sources first."""
        names = [n for n in self.providers if (not only or n in only)]
        errors: dict[str, str] = {}

        def one(name: str) -> list[MediaItem]:
            p, got = self.providers[name], []
            if not self.usable(name):
                errors[name] = "skipped (recently failing)"
                return []
            for q in queries:
                try:
                    got += p.search_media(q, media_type, per_provider)
                    self._ok(name)
                except Exception as exc:              # any failure: note it, carry on without this source
                    self._failed(name, exc)
                    errors[name] = _short(exc)
                    if not self.usable(name):
                        break
                if len(got) >= per_provider * 2:
                    break
            return got

        with ThreadPoolExecutor(max_workers=max(1, len(names))) as pool:
            results = list(pool.map(one, names))
        return self.dedupe([i for r in results for i in r]), errors

    @staticmethod
    def dedupe(items: list[MediaItem]) -> list[MediaItem]:
        seen: dict[str, MediaItem] = {}
        out: list[MediaItem] = []
        for it in items:
            keys = {re.sub(r"^https?://(www\.)?", "", it.canonical_url.lower()).rstrip("/")}
            if len(_norm_title(it.title).split()) >= 3:
                keys.add(f"{it.media_type}:{_norm_title(it.title)}")
            if it.original_url:
                keys.add(it.original_url.lower())
            if any(k in seen for k in keys):
                continue
            for k in keys:
                seen[k] = it
            out.append(it)
        return out

    # ---- checks and files
    def resolve(self, item: MediaItem) -> tuple[Provider, str] | None:
        """Where an Openverse item really lives, if it is one of our own sources."""
        url = item.canonical_url
        m = re.search(r"images\.nasa\.gov/details/([^/?#]+)", url)
        if m and "nasa" in self.providers:
            return self.providers["nasa"], m.group(1)
        m = re.search(r"commons\.wikimedia\.org/wiki/(File:[^?#]+)", url)
        if m and "wikimedia" in self.providers:
            import urllib.parse
            return self.providers["wikimedia"], urllib.parse.unquote(m.group(1)).replace("_", " ")
        m = re.search(r"metmuseum\.org/art/collection/search/(\d+)", url)
        if m and "met" in self.providers:
            return self.providers["met"], m.group(1)
        return None

    def verify(self, item: MediaItem) -> tuple[Rights, Authenticity]:
        p = self.providers[item.provider]
        try:
            rights = p.verify_rights(item)
        except Exception as exc:
            rights = Rights(REVIEW, item.licence, f"rights check failed: {str(exc)[:120]}")
        return rights, p.authenticity(item)

    def download(self, item: MediaItem, folder: Path) -> Path:
        return self.providers[item.provider].download_media(item, folder)

    def get_original_url(self, item: MediaItem) -> str:
        return self.providers[item.provider].get_original_url(item)
