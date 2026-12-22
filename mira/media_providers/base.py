"""The common shape of every media source: search, look up, find the original, check the rights, download.

Authenticity (who really published this?) and rights (may we use it, and on what terms?) are two separate
properties and are stored separately: a free CC BY photo on a community site can be perfectly legal and still not
be the publisher's own picture; an agency's image can be authentic and carry a third party's copyright.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..http import HttpError, request
from ..retry import ClassifiedError, FailureClass
from ..util import now

Fetch = Callable[..., bytes]            # fetch(url, params=..., headers=..., limit=...) -> bytes (injected in tests)

# ---- rights
CLEAR, REVIEW, REJECTED = "CLEAR", "REVIEW", "REJECTED"
# the licences that may be used without a person looking, and the rights_basis Mira stores for them
AUTO_BASIS = {"PUBLIC_DOMAIN": "PUBLIC_DOMAIN", "CC0": "CC0", "CC_BY": "CC_BY", "CC_BY_SA": "CC_BY_SA"}

# ---- authenticity: how close is this copy to the people who made it?
OFFICIAL, ARCHIVE, MIRROR, COMMUNITY, AGGREGATED, UNKNOWN = (
    "OFFICIAL_PUBLISHER", "INSTITUTIONAL_ARCHIVE", "MIRROR_OF_OFFICIAL", "COMMUNITY_HOSTED", "AGGREGATED_REPOST",
    "UNKNOWN")
AUTH_WEIGHT = {OFFICIAL: 1.0, ARCHIVE: 0.85, MIRROR: 0.6, COMMUNITY: 0.4, UNKNOWN: 0.3, AGGREGATED: 0.1}
REPOST_WORDS = re.compile(r"\b(reaction|reacts|compilation|reupload|re-upload|fan[- ]?made|parody|mashup|"
                          r"best of|top \d+|remix|ai[- ]generated|edit by)\b", re.I)
OFFICIAL_NAMES = re.compile(r"\b(nasa|esa\b|european space agency|jaxa|stsci|jpl|noaa|usgs|smithsonian|national archives|"
                            r"library of congress|metropolitan museum|rijksmuseum|cern|eso\b|national gallery|"
                            r"national park service|u\.?s\.? (air force|navy|army|department)|white house)", re.I)


@dataclass
class MediaItem:
    provider: str
    item_id: str
    title: str
    media_type: str                              # image | video | audio
    canonical_url: str                           # the publisher's page for this item
    original_url: str | None = None              # the original file
    preview_url: str | None = None
    description: str = ""
    creator: str | None = None
    publisher: str | None = None                 # who put it out: an agency, a museum, a person
    published: str | None = None
    keywords: list[str] = field(default_factory=list)
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    licence: str = "UNKNOWN"                     # PUBLIC_DOMAIN | CC0 | CC_BY | CC_BY_SA | CC_BY_NC.. | UNKNOWN ...
    licence_url: str | None = None
    attribution: str | None = None
    retrieved_at: str = field(default_factory=now)
    raw: dict[str, Any] = field(default_factory=dict)      # what the provider said about rights, kept as evidence

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Rights:
    status: str                                  # CLEAR | REVIEW | REJECTED
    basis: str                                   # PUBLIC_DOMAIN | CC0 | CC_BY | CC_BY_SA | UNKNOWN ...
    reason: str
    conditions: list[str] = field(default_factory=list)    # what we must do to use it (credit, share-alike)
    attribution: str | None = None
    verified_at: str = field(default_factory=now)
    evidence: str = ""                           # where the rights statement was read


@dataclass
class Authenticity:
    level: str
    confidence: float
    reason: str

    @property
    def weight(self) -> float:
        return AUTH_WEIGHT[self.level]


class ProviderError(ClassifiedError):
    pass


def strip_html(text: str | None) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", text or "")).replace("\xa0", " ").strip()


def clean(text: str | None, n: int = 600) -> str:
    return re.sub(r"\s+", " ", strip_html(text))[:n]


def licence_from_url(url: str | None, text: str = "") -> str:
    """Normalise a licence URL or name ("CC BY-SA 4.0") to our short code."""
    u, t = (url or "").lower(), (text or "").lower().strip()
    if "publicdomain/zero" in u or t in ("cc0", "cc0 1.0", "cc zero"):
        return "CC0"
    if "publicdomain/mark" in u or t.startswith(("public domain", "pd-", "pd ")):
        return "PUBLIC_DOMAIN"
    m = re.search(r"creativecommons\.org/licenses/([a-z\-]+)/", u)
    code = m.group(1) if m else None
    if not code:
        m2 = re.match(r"cc[ \-]by((?:[ \-](?:sa|nc|nd))*)", t)
        code = "by" + m2.group(1).replace(" ", "-") if m2 else None
    if code:
        return {"by": "CC_BY", "by-sa": "CC_BY_SA"}.get(code, "CC_" + code.upper().replace("-", "_"))
    if "rightsstatements.org/vocab/noc" in u:
        return "NO_KNOWN_COPYRIGHT"
    if "rightsstatements.org/vocab/inc" in u:
        return "IN_COPYRIGHT"
    return "UNKNOWN"


def decide(item: MediaItem, licence: str, evidence: str, *, review: str | None = None,
           attribution: str | None = None) -> Rights:
    """The one rule for what may go in a video without a person looking."""
    credit = attribution or item.attribution or (f"{item.creator} / {item.publisher or item.provider}"
                                                 if item.creator else item.publisher)
    if licence.startswith("CC_") and licence not in ("CC_BY", "CC_BY_SA"):
        return Rights(REJECTED, licence, "NonCommercial or NoDerivatives licences are not used", evidence=evidence)
    if licence in ("IN_COPYRIGHT",):
        return Rights(REJECTED, licence, "marked as in copyright", evidence=evidence)
    if licence not in AUTO_BASIS:
        return Rights(REVIEW, licence, review or "the licence is not clear; check the source page", evidence=evidence)
    if review:
        return Rights(REVIEW, licence, review, evidence=evidence, attribution=credit)
    conditions = []
    if licence in ("CC_BY", "CC_BY_SA"):
        if not credit:
            return Rights(REVIEW, licence, "needs a credit line and none is given", evidence=evidence)
        conditions.append(f"credit: {credit}")
    if licence == "CC_BY_SA":
        conditions.append("share-alike: show the licence name and link next to the credit")
    return Rights(CLEAR, licence, f"{licence.replace('_', ' ')} stated by the publisher", conditions, credit, evidence=evidence)


class Provider:
    """Subclass and fill in `_search`, `_get`, `rights_of` and `authenticity_of`."""

    name = "provider"
    label = "Provider"
    media_types: tuple[str, ...] = ("image",)
    key_env: str | None = None                   # optional free key (more requests; works without it)
    min_interval = 1.0                           # seconds between requests (rate limit)
    cache_days = 2

    def __init__(self, fetch: Fetch | None = None, cache_dir: Path | None = None, key: str | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self._fetch, self.cache_dir, self.key = fetch or request, cache_dir, key
        self._sleep, self._clock = sleep, clock
        self._last = 0.0
        self._lock = threading.Lock()

    # ---- the common interface
    def search_media(self, query: str, media_type: str | None = None, limit: int = 8) -> list[MediaItem]:
        if media_type and media_type not in self.media_types:
            return []
        return self._search(query, media_type, limit)

    def get_metadata(self, item_id: str) -> MediaItem:
        return self._get(item_id)

    def get_original_url(self, item: MediaItem) -> str:
        if not item.original_url:
            item = self.get_metadata(item.item_id)
        if not item.original_url:
            raise ProviderError(FailureClass.PERMANENT, f"{self.label} gives no original file for {item.item_id}")
        return item.original_url

    def verify_rights(self, item: MediaItem) -> Rights:
        return self.rights_of(item)

    def authenticity(self, item: MediaItem) -> Authenticity:
        text = f"{item.title} {item.description}"
        if REPOST_WORDS.search(item.title):
            return Authenticity(AGGREGATED, 0.8, "the title says it is a reaction, compilation or re-upload")
        got = self.authenticity_of(item)
        if got.level in (OFFICIAL, ARCHIVE) and REPOST_WORDS.search(text[:400]):
            return Authenticity(MIRROR, 0.4, "described as an edit or compilation, not the publisher's own file")
        return got

    def download_media(self, item: MediaItem, folder: Path, limit: int = 120_000_000) -> Path:
        url = self.get_original_url(item)
        folder.mkdir(parents=True, exist_ok=True)
        ext = Path(re.sub(r"[?#].*", "", url)).suffix.lower()
        ext = ext if re.fullmatch(r"\.[a-z0-9]{2,4}", ext) else (".mp4" if item.media_type == "video" else ".jpg")
        path = folder / f"{self.name}_{hashlib.sha1(item.item_id.encode()).hexdigest()[:12]}{ext}"
        if not path.is_file():
            self._throttle()
            data = self._fetch(url, limit=limit, timeout=120)
            tmp = path.with_suffix(path.suffix + ".part")
            tmp.write_bytes(data)
            tmp.replace(path)
        return path

    # ---- to be filled in
    def _search(self, query: str, media_type: str | None, limit: int) -> list[MediaItem]:
        raise NotImplementedError

    def _get(self, item_id: str) -> MediaItem:
        raise NotImplementedError

    def rights_of(self, item: MediaItem) -> Rights:
        raise NotImplementedError

    def authenticity_of(self, item: MediaItem) -> Authenticity:
        return Authenticity(UNKNOWN, 0.3, "no information about the publisher")

    # ---- plumbing: rate limit, cache, JSON
    def _throttle(self) -> None:
        with self._lock:
            wait = self._last + self.min_interval - self._clock()
            if wait > 0:
                self._sleep(wait)
            self._last = self._clock()

    def json(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any:
        """GET JSON with caching, rate limiting and the shared retry policy."""
        key = hashlib.sha256(json.dumps([url, params, sorted((headers or {}).items())], sort_keys=True,
                                        default=str).encode()).hexdigest()[:24]
        cached = self.cache_dir / self.name / f"{key}.json" if self.cache_dir else None
        if cached and cached.is_file() and time.time() - cached.stat().st_mtime < self.cache_days * 86400:
            return json.loads(cached.read_text(encoding="utf-8"))
        self._throttle()
        raw = self._fetch(url, params=params, headers=headers, retries=2, timeout=25)
        text = raw.decode("utf-8", "replace")
        if text.lstrip().startswith("<"):        # a challenge or error page, not data
            raise ProviderError(FailureClass.PERMISSION, f"{self.label} sent a web page instead of data "
                                                          "(it may be blocking automated requests)")
        data = json.loads(text)
        if cached:
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data
