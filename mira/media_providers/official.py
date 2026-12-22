"""Official and institutional sources: NASA, Wikimedia Commons, Smithsonian, Library of Congress, the Met, Europeana.

Facts below were checked against each service's live API (December 2026); the Met's old search endpoint was
retired on 2026-10-01 and v1.1 is used. None of these needs a paid plan.
"""
from __future__ import annotations

import re
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ..retry import ClassifiedError, FailureClass
from .base import (ARCHIVE, COMMUNITY, MIRROR, OFFICIAL, OFFICIAL_NAMES, UNKNOWN, Authenticity, MediaItem, Provider,
                   ProviderError, Rights, REVIEW, clean, decide, licence_from_url)

# organisations whose material NASA publishes under its own media guidelines (credit lines)
NASA_FAMILY = re.compile(r"\b(nasa|esa|csa|stsci|space telescope science institute|jpl|caltech|goddard|gsfc|msfc|"
                         r"jsc|ksc|arc|grc|larc|afrc|ssc|nasa/|esa/|hubble|webb|swri|u\.?s\.? geological survey|usgs|"
                         r"noaa|johns hopkins|apl|national archives|public domain)\b", re.I)
THIRD_PARTY = re.compile(r"(©|\(c\)|copyright|courtesy of|used with permission|getty|shutterstock|associated press|"
                         r"\bap photo|reuters|all rights reserved)", re.I)


class NasaProvider(Provider):
    """NASA Image and Video Library: images-api.nasa.gov, no key, images and video."""
    name, label, media_types, min_interval = "nasa", "NASA Image and Video Library", ("image", "video"), 0.5

    def _item(self, entry: dict[str, Any]) -> MediaItem | None:
        d = (entry.get("data") or [{}])[0]
        nid = d.get("nasa_id")
        if not nid:
            return None
        thumb = next((x["href"] for x in entry.get("links", []) if x.get("rel") == "preview"), None)
        credit = d.get("secondary_creator") or d.get("photographer") or d.get("center") or "NASA"
        return MediaItem(
            self.name, nid, clean(d.get("title"), 200), d.get("media_type", "image"), f"https://images.nasa.gov/details/{nid}",
            preview_url=thumb, description=clean(d.get("description_508") or d.get("description")),
            creator=d.get("secondary_creator") or d.get("photographer"), publisher=f"NASA ({d.get('center', 'HQ')})",
            published=(d.get("date_created") or "")[:10], keywords=d.get("keywords") or [],
            licence="PUBLIC_DOMAIN", attribution=f"NASA / {credit}".replace("NASA / NASA", "NASA"),
            raw={"center": d.get("center"), "secondary_creator": d.get("secondary_creator"),
                 "nasa_ref": "https://www.nasa.gov/nasa-brand-center/images-and-media/"})

    def _search(self, query, media_type, limit):
        params = {"q": query, "page_size": max(limit, 1)}
        if media_type:
            params["media_type"] = media_type
        data = self.json("https://images-api.nasa.gov/search", params)
        items = [self._item(e) for e in data.get("collection", {}).get("items", [])]
        return [i for i in items if i][:limit]

    def _get(self, item_id):
        files = [x["href"] for x in self.json(f"https://images-api.nasa.gov/asset/{quote(item_id, safe='')}")["collection"]["items"]]
        meta = next((f for f in files if f.endswith("metadata.json")), None)
        info = self.json(meta.replace("http://", "https://")) if meta else {}
        kind = "video" if any(f.endswith((".mp4", ".mov")) for f in files) else "image"
        item = MediaItem(self.name, item_id, clean(info.get("AVAIL:Title") or item_id, 200), kind,
                         f"https://images.nasa.gov/details/{item_id}", description=clean(info.get("AVAIL:Description")),
                         publisher=f"NASA ({info.get('AVAIL:Center', '')})", published=(info.get("AVAIL:DateCreated") or "")[:10],
                         licence="PUBLIC_DOMAIN", creator=info.get("AVAIL:SecondaryCreator") or info.get("AVAIL:Photographer"),
                         raw={"center": info.get("AVAIL:Center"), "secondary_creator": info.get("AVAIL:SecondaryCreator")})
        pick = ("~medium.mp4", "~mobile.mp4", "~small.mp4", "~orig.mp4") if kind == "video" else ("~large.jpg", "~orig.jpg", "~medium.jpg")
        for suffix in pick:        # a medium file is plenty for a 1080p video and far smaller than the original
            hit = next((f for f in files if f.endswith(suffix)), None)
            if hit:
                item.original_url = hit.replace("http://", "https://")
                break
        item.attribution = "NASA" + (f" / {item.creator}" if item.creator else "")
        return item

    def rights_of(self, item):
        who = f"{item.raw.get('secondary_creator') or ''} {item.attribution or ''}"
        text = f"{item.title} {item.description}"
        evidence = "NASA Media Usage Guidelines (nasa.gov); credit line and description read from the library entry"
        if THIRD_PARTY.search(text) or (who.strip() and not NASA_FAMILY.search(who)):
            return decide(item, "PUBLIC_DOMAIN", evidence,
                          review="the entry names a credit or notice outside NASA's own material; confirm the terms")
        r = decide(item, "PUBLIC_DOMAIN", evidence, attribution=item.attribution or "NASA")
        r.conditions = [f"credit: {r.attribution}", "do not imply NASA endorsement"]
        return r

    def authenticity_of(self, item):
        return Authenticity(OFFICIAL, 0.95, "published by NASA in its own media library")


class WikimediaProvider(Provider):
    """Wikimedia Commons (MediaWiki API, no key). Community-hosted: the licence is read per file."""
    name, label, media_types, min_interval = "wikimedia", "Wikimedia Commons", ("image", "video"), 1.0
    URL = "https://commons.wikimedia.org/w/api.php"
    FIELDS = ("LicenseShortName|LicenseUrl|Artist|Credit|Restrictions|ObjectName|ImageDescription|DateTimeOriginal|"
              "AttributionRequired|UsageTerms|Attribution")

    def _item(self, page: dict[str, Any]) -> MediaItem | None:
        info = (page.get("imageinfo") or [None])[0]
        if not info:
            return None
        md = {k: v.get("value") for k, v in (info.get("extmetadata") or {}).items()}
        kind = "video" if info.get("mediatype") == "VIDEO" else "image" if info.get("mediatype") in ("BITMAP", "DRAWING") else None
        if not kind:
            return None
        title = page["title"].removeprefix("File:")
        lic_name = clean(md.get("LicenseShortName"))
        lic = licence_from_url(md.get("LicenseUrl"), lic_name)
        if lic == "UNKNOWN" and re.search(r"\b(pd|public domain|cc0)", lic_name, re.I):
            lic = licence_from_url(None, lic_name) if lic_name.lower().startswith(("public", "pd", "cc0")) else "PUBLIC_DOMAIN"
        artist, credit = clean(md.get("Artist"), 160), clean(md.get("Credit"), 160)
        return MediaItem(
            self.name, page["title"], clean(md.get("ObjectName") or title, 200), kind, info.get("descriptionurl") or
            f"https://commons.wikimedia.org/wiki/{page['title'].replace(' ', '_')}", original_url=info.get("url"),
            preview_url=info.get("thumburl"), description=clean(md.get("ImageDescription")), creator=artist or None,
            publisher=credit or None, published=clean(md.get("DateTimeOriginal"), 40), width=info.get("width"),
            height=info.get("height"), duration=info.get("duration"), licence=lic, licence_url=md.get("LicenseUrl"),
            attribution=" - ".join(x for x in (artist, lic_name) if x) or None,
            raw={"license_name": lic_name, "restrictions": clean(md.get("Restrictions")), "credit": credit,
                 "attribution_required": clean(md.get("AttributionRequired"))})

    def _query(self, **params):
        base = {"action": "query", "format": "json", "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata|mediatype",
                "iiurlwidth": 1280, "iiextmetadatafilter": self.FIELDS}
        data = self.json(self.URL, {**base, **params})
        if "error" in data:       # e.g. cirrussearch-too-busy: their search is overloaded, not our mistake
            raise ProviderError(FailureClass.TRANSIENT, f"{self.label}: {data['error'].get('code')}")
        return data

    def _search(self, query, media_type, limit):
        extra = " filetype:video" if media_type == "video" else " filetype:bitmap" if media_type == "image" else ""
        data = self._query(generator="search", gsrsearch=query + extra, gsrnamespace=6, gsrlimit=max(limit, 1))
        pages = sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
        return [i for i in (self._item(p) for p in pages) if i][:limit]

    def _get(self, item_id):
        data = self._query(titles=item_id)
        item = self._item(next(iter(data["query"]["pages"].values())))
        if not item:
            raise ProviderError(FailureClass.PERMANENT, f"{self.label}: {item_id} has no usable media")
        return item

    def rights_of(self, item):
        ev = f"Commons file page {item.canonical_url}: licence '{item.raw.get('license_name')}'"
        restrictions = item.raw.get("restrictions")
        note = f"file carries restrictions ({restrictions}); personality, trademark or similar rights" if restrictions else None
        return decide(item, item.licence, ev, review=note)

    def authenticity_of(self, item):
        who = f"{item.creator or ''} {item.publisher or ''}"
        if OFFICIAL_NAMES.search(who):
            return Authenticity(MIRROR, 0.6, "a Commons copy credited to an official publisher; verify at the source")
        return Authenticity(COMMUNITY, 0.4, "uploaded by a Commons contributor")


class SmithsonianProvider(Provider):
    """Smithsonian Open Access (api.si.edu via api.data.gov). Free key optional: DEMO_KEY works at a low limit."""
    name, label, media_types, key_env, min_interval = "smithsonian", "Smithsonian Open Access", ("image",), "SMITHSONIAN_API_KEY", 1.5

    def _item(self, row: dict[str, Any]) -> MediaItem | None:
        c = row.get("content") or {}
        dnr = c.get("descriptiveNonRepeating") or {}
        media = next((m for m in (dnr.get("online_media") or {}).get("media", []) if m.get("type") == "Images"), None)
        if not media:
            return None
        notes = " ".join(n.get("content", "") for n in (c.get("freetext") or {}).get("notes", []))
        names = (c.get("freetext") or {}).get("name") or []
        return MediaItem(
            self.name, row["id"], clean(row.get("title"), 200), "image", dnr.get("record_link") or "https://www.si.edu/openaccess",
            original_url=media.get("content"), preview_url=media.get("thumbnail"), description=clean(notes),
            creator=names[0]["content"] if names else None, publisher=dnr.get("unit_name") or row.get("unitCode"),
            published=((c.get("freetext") or {}).get("date") or [{}])[0].get("content"),
            licence="CC0" if (media.get("usage") or {}).get("access") == "CC0" else "UNKNOWN",
            attribution=f"Smithsonian Institution, {dnr.get('unit_name') or row.get('unitCode')}",
            raw={"usage": media.get("usage"), "data_source": dnr.get("data_source")})

    def _search(self, query, media_type, limit):
        data = self.json("https://api.si.edu/openaccess/api/v1.0/search",
                         {"q": f'{query} AND online_media_type:"Images"', "api_key": self.key or "DEMO_KEY", "rows": max(limit, 1)})
        return [i for i in (self._item(r) for r in data["response"]["rows"]) if i][:limit]

    def _get(self, item_id):
        data = self.json(f"https://api.si.edu/openaccess/api/v1.0/content/{item_id}", {"api_key": self.key or "DEMO_KEY"})
        item = self._item(data["response"])
        if not item:
            raise ProviderError(FailureClass.PERMANENT, f"{self.label}: {item_id} has no image")
        return item

    def rights_of(self, item):
        return decide(item, item.licence, f"Smithsonian record {item.canonical_url}: media usage '{(item.raw.get('usage') or {}).get('access')}'",
                      review=None if item.licence == "CC0" else "not marked CC0 in the Smithsonian record")

    def authenticity_of(self, item):
        return Authenticity(ARCHIVE, 0.9, "held and described by a Smithsonian unit")


class LocProvider(Provider):
    """Library of Congress (loc.gov JSON API, no key). Rights are per item and often 'no known restrictions'.
    loc.gov currently answers some automated clients with a Cloudflare challenge; that is reported as a provider
    problem and the other sources carry on."""
    name, label, media_types, min_interval = "loc", "Library of Congress", ("image",), 3.0

    def _item(self, r: dict[str, Any]) -> MediaItem | None:
        imgs = r.get("image_url") or []
        url = r.get("url") or r.get("id") or ""
        if not imgs or not url:
            return None
        rights = clean(" ".join(r.get("rights") or []) if isinstance(r.get("rights"), list) else r.get("rights") or r.get("rights_advisory") or "", 400)
        best = max(imgs, key=lambda u: ("full" in u or "master" in u, len(u)))
        return MediaItem(self.name, url.rstrip("/").rsplit("/", 1)[-1], clean(r.get("title"), 200), "image", url.split("?")[0],
                         original_url=best, preview_url=imgs[0], description=clean(" ".join(r.get("description") or [])),
                         creator=(r.get("contributor") or [None])[0] if isinstance(r.get("contributor"), list) else r.get("contributor"),
                         publisher="Library of Congress", published=str(r.get("date") or ""),
                         licence="PUBLIC_DOMAIN" if re.search(r"public domain", rights, re.I) else "UNKNOWN",
                         attribution="Library of Congress", raw={"rights": rights})

    def _search(self, query, media_type, limit):
        data = self.json("https://www.loc.gov/photos/", {"q": query, "fo": "json", "c": max(limit, 1)})
        return [i for i in (self._item(r) for r in data.get("results", [])) if i][:limit]

    def _get(self, item_id):
        data = self.json(f"https://www.loc.gov/item/{item_id}/", {"fo": "json"})
        item = self._item({**data.get("item", {}), "image_url": [x.get("image_url", [None])[0] for x in data.get("resources", [])
                                                                  if x.get("image_url")], "url": f"https://www.loc.gov/item/{item_id}/"})
        if not item:
            raise ProviderError(FailureClass.PERMANENT, f"{self.label}: {item_id} has no image")
        return item

    def rights_of(self, item):
        return decide(item, item.licence, f"Library of Congress record {item.canonical_url}: '{item.raw.get('rights')}'",
                      review=None if item.licence == "PUBLIC_DOMAIN" else
                      "the Library's rights note is not a clear public-domain statement (often 'no known restrictions')")

    def authenticity_of(self, item):
        return Authenticity(ARCHIVE, 0.9, "held and described by the Library of Congress")


class MetProvider(Provider):
    """The Metropolitan Museum of Art Open Access (CC0), no key. Search v1.1 returns ids; each is then fetched."""
    name, label, media_types, min_interval = "met", "The Met Open Access", ("image",), 0.3
    BASE = "https://collectionapi.metmuseum.org/public/collection"

    def _from(self, o: dict[str, Any]) -> MediaItem | None:
        if not o.get("objectID") or not o.get("primaryImage"):
            return None
        who = o.get("artistDisplayName") or o.get("culture") or None
        return MediaItem(self.name, str(o["objectID"]), clean(o.get("title"), 200), "image", o.get("objectURL") or "",
                         original_url=o["primaryImage"], preview_url=o.get("primaryImageSmall"),
                         description=clean(f"{o.get('objectName', '')} {o.get('medium', '')} {o.get('objectDate', '')} {o.get('department', '')}"),
                         creator=who, publisher="The Metropolitan Museum of Art", published=o.get("objectDate"),
                         keywords=[t["term"] for t in o.get("tags") or []],
                         licence="CC0" if o.get("isPublicDomain") else "UNKNOWN", attribution=f"The Metropolitan Museum of Art, {o.get('creditLine', '')}".strip(", "),
                         raw={"isPublicDomain": o.get("isPublicDomain"), "rights": o.get("rightsAndReproduction")})

    def _search(self, query, media_type, limit):
        ids = self.json(f"{self.BASE}/v1.1/search", {"q": query, "hasImages": "true", "isPublicDomain": "true", "limit": limit * 2}).get("objectIDs") or []
        with ThreadPoolExecutor(3) as pool:
            got = list(pool.map(lambda i: self._get_safe(str(i)), ids[:limit + 2]))
        return [g for g in got if g][:limit]

    def _get_safe(self, item_id):
        try:
            return self._get(item_id)
        except ClassifiedError as exc:      # one object that cannot be fetched (404, no image) is skipped, not a failed source
            if exc.failure in (FailureClass.PERMANENT, FailureClass.VALIDATION):
                return None
            raise

    def _get(self, item_id):
        item = self._from(self.json(f"{self.BASE}/v1/objects/{item_id}"))
        if not item:
            raise ProviderError(FailureClass.PERMANENT, f"{self.label}: {item_id} has no image")
        return item

    def rights_of(self, item):
        return decide(item, item.licence, f"Met object page {item.canonical_url}: isPublicDomain={item.raw.get('isPublicDomain')} (Open Access, CC0)",
                      review=None if item.licence == "CC0" else "not marked public domain by the museum")

    def authenticity_of(self, item):
        return Authenticity(OFFICIAL, 0.95, "published by the museum that holds the object")


class EuropeanaProvider(Provider):
    """Europeana (api.europeana.eu Search API v2). Free key at pro.europeana.eu; the public 'api2demo' key works
    at a low limit. Only openly reusable records are asked for (reusability=open: CC0, public domain mark, BY, BY-SA)."""
    name, label, media_types, key_env, min_interval = "europeana", "Europeana", ("image", "video"), "EUROPEANA_API_KEY", 1.0
    URL = "https://api.europeana.eu/record/v2"

    def _item(self, r: dict[str, Any]) -> MediaItem | None:
        shown = (r.get("edmIsShownBy") or [None])[0]
        if not shown:
            return None
        rights = (r.get("rights") or [""])[0]
        provider = (r.get("dataProvider") or [""])[0]
        creator = (r.get("dcCreator") or [None])[0]
        return MediaItem(self.name, r["id"], clean((r.get("title") or [r["id"]])[0], 200), "video" if r.get("type") == "VIDEO" else "image",
                         r.get("guid") or f"https://www.europeana.eu/item{r['id']}", original_url=shown,
                         preview_url=(r.get("edmPreview") or [None])[0], description=clean(" ".join(r.get("dcDescription") or [])),
                         creator=creator, publisher=provider, published=(r.get("year") or [None])[0],
                         licence=licence_from_url(rights), licence_url=rights,
                         attribution=f"{creator + ', ' if creator else ''}{provider}, via Europeana",
                         raw={"rights": rights, "provider": (r.get("provider") or [""])[0], "country": (r.get("country") or [""])[0]})

    def _search(self, query, media_type, limit):
        params = {"wskey": self.key or "api2demo", "query": query, "rows": max(limit, 1), "media": "true", "reusability": "open"}
        if media_type:
            params["qf"] = f"TYPE:{media_type.upper()}"
        return [i for i in (self._item(r) for r in self.json(f"{self.URL}/search.json", params).get("items", [])) if i][:limit]

    def _get(self, item_id):
        data = self.json(f"{self.URL}/search.json", {"wskey": self.key or "api2demo", "query": f'europeana_id:"{item_id}"', "rows": 1})
        item = self._item((data.get("items") or [{}])[0]) if data.get("items") else None
        if not item:
            raise ProviderError(FailureClass.PERMANENT, f"{self.label}: {item_id} not found")
        return item

    def rights_of(self, item):
        return decide(item, item.licence, f"Europeana record {item.canonical_url}: rights statement {item.raw.get('rights')}")

    def authenticity_of(self, item):
        return Authenticity(ARCHIVE, 0.85, f"held by {item.publisher or 'a cultural institution'} and shown through Europeana")
