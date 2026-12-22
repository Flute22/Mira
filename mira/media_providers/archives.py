"""Internet Archive and Openverse: wide nets that find a lot and certify little, so their rights are checked
harder (Internet Archive) or only at the original source (Openverse)."""
from __future__ import annotations

import re
import urllib.parse
from typing import Any, Callable

from ..retry import FailureClass
from .base import (ARCHIVE, COMMUNITY, MIRROR, Authenticity, MediaItem, Provider, ProviderError, Rights, clean, decide,
                   licence_from_url, REVIEW)

IA_OFFICIAL = {"nasa", "nasa_images", "smithsonian", "library_of_congress", "nara", "usarmy", "usnavy", "usairforce",
               "stsci", "noaa", "usgs", "whitehouse", "cspan", "us_government"}


class InternetArchiveProvider(Provider):
    """archive.org advanced search + item metadata, no key. Anyone can upload, so only an explicit CC / public-domain
    licence in the item (or an agency collection) is accepted automatically."""
    name, label, media_types, min_interval = "internet_archive", "Internet Archive", ("image", "video"), 1.5
    FIELDS = ("identifier", "title", "description", "licenseurl", "creator", "date", "mediatype", "collection")

    def _item(self, d: dict[str, Any]) -> MediaItem:
        coll = d.get("collection") or []
        coll = [coll] if isinstance(coll, str) else coll
        creator = d.get("creator")
        creator = ", ".join(creator) if isinstance(creator, list) else creator
        desc = d.get("description")
        desc = " ".join(desc) if isinstance(desc, list) else desc
        return MediaItem(self.name, d["identifier"], clean(d.get("title") if isinstance(d.get("title"), str) else str(d.get("title")), 200),
                         "video" if d.get("mediatype") == "movies" else "image", f"https://archive.org/details/{d['identifier']}",
                         description=clean(desc), creator=creator, publisher=creator, published=(d.get("date") or "")[:10],
                         licence=licence_from_url(d.get("licenseurl")), licence_url=d.get("licenseurl"),
                         attribution=f"{creator or 'Internet Archive'}, via the Internet Archive",
                         preview_url=f"https://archive.org/services/img/{d['identifier']}",
                         raw={"collections": coll, "uploader": d.get("uploader")})

    def _search(self, query, media_type, limit):
        kinds = {"video": "movies", "image": "image"}.get(media_type or "", "(movies OR image)")
        q = f"({query}) AND mediatype:{kinds}"
        qs = urllib.parse.urlencode([("q", q), *[("fl[]", f) for f in self.FIELDS], ("rows", max(limit, 1)),
                                     ("sort[]", "downloads desc"), ("output", "json")])
        data = self.json(f"https://archive.org/advancedsearch.php?{qs}")
        return [self._item(d) for d in data.get("response", {}).get("docs", [])][:limit]

    def _get(self, item_id):
        data = self.json(f"https://archive.org/metadata/{item_id}")
        md = data.get("metadata") or {}
        item = self._item({**md, "identifier": item_id})
        files = data.get("files") or []
        if item.media_type == "video":
            pool = [f for f in files if f.get("format") in ("h.264", "MPEG4", "512Kb MPEG4") or f.get("name", "").endswith(".mp4")]
            pool = [f for f in pool if 0 < int(f.get("size") or 0) < 110_000_000]
        else:
            pool = [f for f in files if f.get("name", "").lower().endswith((".jpg", ".jpeg", ".png")) and "thumb" not in f.get("name", "").lower()]
        if pool:
            best = max(pool, key=lambda f: int(f.get("size") or 0))
            item.original_url = f"https://archive.org/download/{item_id}/{urllib.parse.quote(best['name'])}"
        return item

    def rights_of(self, item):
        coll = {c.lower() for c in item.raw.get("collections", [])}
        ev = f"Internet Archive item {item.canonical_url}: licenseurl={item.licence_url or 'none'}, collections={sorted(coll)[:4]}"
        if item.licence != "UNKNOWN":
            return decide(item, item.licence, ev)
        if coll & IA_OFFICIAL and not item.licence_url:
            return Rights(REVIEW, "UNKNOWN", "inside an agency collection but with no licence stated on the item", evidence=ev)
        return Rights(REVIEW, "UNKNOWN", "no licence stated; uploads here are not checked for rights", evidence=ev)

    def authenticity_of(self, item):
        coll = {c.lower() for c in item.raw.get("collections", [])}
        if coll & IA_OFFICIAL:
            return Authenticity(ARCHIVE, 0.6, "inside an agency or archive collection (still an upload, not the publisher's site)")
        return Authenticity(COMMUNITY, 0.35, "uploaded by a member of the public")


class OpenverseProvider(Provider):
    """Openverse (api.openverse.org, anonymous use allowed at a low rate). A search index only: it tells us where an
    item lives; the licence is checked again at that original source, and an item that cannot be traced to a source we
    can ask goes to human review."""
    name, label, media_types, min_interval = "openverse", "Openverse (discovery only)", ("image",), 2.0
    resolver: Callable[[MediaItem], tuple[Provider, str] | None] | None = None

    def _item(self, r: dict[str, Any]) -> MediaItem:
        lic = {"cc0": "CC0", "pdm": "PUBLIC_DOMAIN", "by": "CC_BY", "by-sa": "CC_BY_SA"}.get(r.get("license", ""), "CC_" + str(r.get("license", "")).upper().replace("-", "_"))
        return MediaItem(self.name, r["id"], clean(r.get("title"), 200) or r["id"], "image", r.get("foreign_landing_url") or r.get("url") or "",
                         original_url=r.get("url"), preview_url=r.get("thumbnail"), creator=r.get("creator"),
                         publisher=r.get("source") or r.get("provider"), width=r.get("width"), height=r.get("height"),
                         keywords=[t["name"] for t in r.get("tags") or [] if t.get("name")][:10], licence=lic,
                         licence_url=r.get("license_url"), attribution=r.get("attribution"),
                         raw={"source": r.get("source"), "provider": r.get("provider"), "license_version": r.get("license_version")})

    def _search(self, query, media_type, limit):
        data = self.json("https://api.openverse.org/v1/images/", {"q": query, "page_size": max(limit, 1),
                                                                  "license_type": "commercial,modification"})
        return [self._item(r) for r in data.get("results", [])][:limit]

    def _get(self, item_id):
        return self._item(self.json(f"https://api.openverse.org/v1/images/{item_id}/"))

    def rights_of(self, item):
        found = self.resolver(item) if self.resolver else None
        if found:
            provider, original_id = found
            try:
                original = provider.get_metadata(original_id)
                r = provider.rights_of(original)
                r.evidence = f"re-checked at the original source ({provider.label}): {r.evidence}"
                return r
            except Exception as exc:       # the original could not be asked: not verified
                return Rights(REVIEW, item.licence, f"could not re-check at {provider.label}: {str(exc)[:120]}", evidence="Openverse index")
        return Rights(REVIEW, item.licence, "Openverse is only a search index and this item could not be checked at its original source",
                      evidence=f"Openverse says {item.licence} ({item.licence_url})")

    def authenticity_of(self, item):
        src = (item.raw.get("source") or "").lower()
        if src in ("nasa", "smithsonian", "met", "metropolitan"):
            return Authenticity(MIRROR, 0.55, f"indexed from {src}; confirm at the original")
        return Authenticity(COMMUNITY, 0.3, "found through a general search index")
