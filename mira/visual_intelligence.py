"""Which picture belongs to which sentence, and where on the timeline it goes.

1. analyze  reads what was SAID (the transcript, not the script) sentence by sentence: names, places, events, periods,
            numbers and ideas, and decides what kind of picture the sentence needs.
2. queries  writes several targeted searches, most specific first ("NASA James Webb Space Telescope" before
            "telescope"), never a generic one that would bring in unrelated stock.
3. choose   searches every media source, checks rights and authenticity (media_verification), ranks what is left and
            refuses weak matches: no picture is better than a wrong picture.
4. place    puts each picture at the moment its subject is spoken, picks a layout that does not cover the speaker's
            face, varies the look, and sizes the duration to the sentence.
Everything is rule-based and local; no model or paid service is needed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import media_verification as mv
from .media_providers import MediaHub, MediaItem
from .media_providers.base import CLEAR, REVIEW
from .util import now
from .timeline_engine import Timeline

CAP_STOP = set("The A An This That These Those It We You They He She I But And Or So If When While After Before In On At "
               "For From With As By To Of Is Are Was Were Be Not No Yes Here There Then Now Today Also Just Even Still "
               "However Because Since Once One Some Many Most Every Each Another Our My Your Their His Her Its What "
               "Why How Who Which Where Let Look Imagine Think Remember First Second Finally Next Happy Merry Dear Hello Hi Hey Welcome "
               "Thanks Thank Good Please Sorry Congratulations Thanksgiving Christmas Easter Halloween Birthday Okay OK Alright".split())
CONNECT = {"of", "the", "for", "and", "de", "von", "van"}
ACTIONS = set("landed launched discovered built erupted collapsed signed invented founded crashed exploded orbited "
              "announced died born won lost fought sank flew walked captured revealed photographed observed recorded "
              "tested opened closed destroyed arrived returned began ended".split())
SCIENCE = set("telescope galaxy galaxies nebula planet planets star stars moon sun comet asteroid black hole supernova "
              "cell cells molecule dna virus bacteria satellite rover spacecraft rocket engine reactor atom particle "
              "brain neuron volcano glacier ocean coral fossil crystal mirror lens laser chip processor robot".split())
PLACES = set("city country ocean desert mountain island river lake forest village station base".split())
DULL = set("about after again against also because been before being between both could does doing down during each "
           "even every from have having here into just like made make many more most much only other over said same "
           "should some such than that their them then there these they this those through under very want were "
           "what when where which while will with would your really thing things something people".split())
MIN_RELEVANCE = 0.45


@dataclass
class Need:
    idx: int
    text: str
    start: float                       # when the sentence begins on the finished video
    end: float
    anchor: float                      # when its main subject is spoken
    entities: list[str] = field(default_factory=list)
    years: list[int] = field(default_factory=list)
    numbers: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    concepts: list[str] = field(default_factory=list)
    kind: str = "none"                 # archival | scientific | portrait | place | statistic | concept | none
    media: str = "image"               # preferred media type
    importance: float = 0.0
    complexity: float = 0.0
    queries: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


# ------------------------------------------------------------------ 1. what is being said

def sentences_of(mapped: list[tuple[Any, float, float]]) -> list[list[tuple[Any, float, float]]]:
    out: list[list] = [[]]
    for m in mapped:
        out[-1].append(m)
        if m[0].text.rstrip("\"')").endswith((".", "?", "!", "…")):
            out.append([])
    return [s for s in out if s]


def _entities(words: list[str]) -> list[tuple[str, int]]:
    """Capitalised runs ("James Webb Space Telescope", "Apollo 11", "NASA") and where they start."""
    found, i = [], 0
    while i < len(words):
        w = re.sub(r"^[^\w]+|[^\w]+$", "", words[i])
        starts = bool(w) and (w[0].isupper() and (w not in CAP_STOP) or (w.isupper() and len(w) >= 2) or
                              (w[0].isdigit() and False))
        if starts and not (i == 0 and w in CAP_STOP):
            j, run = i + 1, [w]
            while j < len(words):
                nxt = re.sub(r"^[^\w]+|[^\w]+$", "", words[j])
                if nxt and (nxt[0].isupper() or (nxt.isdigit() and len(nxt) <= 3)) and nxt not in CAP_STOP and not words[j - 1].endswith((",", ";", ".")):
                    run.append(nxt)
                    j += 1
                elif nxt.lower() in CONNECT and j + 1 < len(words) and re.sub(r"\W", "", words[j + 1])[:1].isupper() \
                        and not words[j - 1].endswith((",", ";", ".")):
                    run.append(nxt)
                    j += 1
                else:
                    break
            lone_first = i == 0 and len(run) == 1 and not w.isupper() and not any(c.isdigit() for c in w)
            if not lone_first:                       # "Honestly," at the start of a sentence is just a capital letter
                found.append((" ".join(run), i))
            i = j
        else:
            i += 1
    return found


def analyze(mapped: list[tuple[Any, float, float]], profile: str = "SHORT") -> list[Need]:
    needs: list[Need] = []
    sents = sentences_of(mapped)
    for n, s in enumerate(sents):
        words = [m[0].text for m in s]
        text = " ".join(words)
        start, end = s[0][1], s[-1][2]
        ents = _entities(words)
        years = [int(y) for y in re.findall(r"\b(1[0-9]{3}|20[0-9]{2})s?\b", text)]
        nums = re.findall(r"\b\d[\d,\.]*\s?(?:%|percent|million|billion|trillion|times|x|km|miles|degrees|years|tonnes|tons)", text)
        low = [re.sub(r"\W+", "", w).lower() for w in words]
        acts = [w for w in low if w in ACTIONS]
        sci = [w for w in low if w in SCIENCE]
        concepts = list(dict.fromkeys(w for w in low if len(w) >= 5 and w not in DULL and w not in {e.lower() for e, _ in ents}))
        concepts = sorted(concepts, key=lambda w: (w in SCIENCE, len(w)), reverse=True)[:4]
        main = max(ents, key=lambda e: len(e[0]), default=None)
        sci_hit = next((w for w in low if w in SCIENCE), None)
        anchor_i = main[1] if main else (low.index(sci_hit) if sci_hit else 0)
        need = Need(n, text, start, end, s[min(anchor_i, len(s) - 1)][1], [e for e, _ in ents], years, nums, acts,
                    concepts)
        need.kind, need.media = _kind(ents, years, nums, acts, sci, concepts)
        wc = len(words)
        need.importance = round(min(1.0, 0.25 * bool(ents) + 0.25 * bool(sci) + 0.15 * bool(years) + 0.15 * bool(nums) +
                                    0.1 * bool(acts) + 0.1 * (n == 0 or n == len(sents) - 1) + 0.05 * min(len(ents), 2)), 2)
        need.complexity = round(min(1.0, wc / 30 + 0.1 * len(ents) + 0.1 * len(nums)), 2)
        need.queries = queries_for(need)
        needs.append(need)
    return needs


PLACE_WORDS = {"mount", "mountain", "lake", "river", "island", "city", "ocean", "sea", "desert", "valley", "canyon", "bay",
               "forest", "station", "base", "bridge", "tower", "park", "palace", "temple", "village", "strait"}
ORG_WORDS = {"nasa", "esa", "inc", "corp", "university", "institute", "agency", "company", "association", "ministry"}


def _kind(ents, years, nums, acts, sci, concepts) -> tuple[str, str]:
    """(kind of picture, preferred media) from what the sentence contains."""
    names = [e for e, _ in ents]
    person = [e for e in names if 2 <= len(e.split()) <= 3 and not any(c.isdigit() for c in e)
              and not (set(w.lower() for w in e.split()) & (ORG_WORDS | SCIENCE | PLACE_WORDS))]
    if nums and not names:
        return "statistic", "image"
    if names and acts:
        return "archival", "video"
    if person and not sci:
        return "portrait", "image"
    if names and any(y < 2005 for y in years):
        return "archival", "video"
    if sci:
        return "scientific", "image"
    if any(set(w.lower() for w in e.split()) & PLACE_WORDS for e in names):
        return "place", "image"
    if names:
        return "scientific", "image"
    if len(concepts) >= 2:
        return "concept", "image"
    return "none", "image"


# ------------------------------------------------------------------ 2. what to search for

def queries_for(need: Need) -> list[str]:
    """Targeted searches, most specific first. A named subject always leads; generic words never stand alone."""
    out: list[str] = []
    ents = sorted(need.entities, key=lambda e: (-len(e.split()), e))
    word = {"video": "footage", "image": ""}.get(need.media, "")
    orgs = [e for e in ents if e.isupper() or e.lower() in ORG_WORDS]
    subject = [e for e in ents if e not in orgs]
    if orgs and subject:                                   # "NASA James Webb Space Telescope" beats either alone
        out.append(f"{orgs[0]} {subject[0]}")
        ents = subject + orgs
    for e in ents[:2]:
        if need.years and need.kind == "archival":
            out.append(f"{e} {need.years[0]}")
        out.append(e)
        if word and need.kind == "archival":
            out.append(f"{e} {word}")
    sci = [c for c in need.concepts if c in SCIENCE]
    if ents and sci:
        out.append(f"{ents[0]} {sci[0]}")
    elif sci:
        out.append(" ".join(sci[:2]))
    elif need.concepts and need.kind in ("concept", "place", "scientific"):
        out.append(" ".join(need.concepts[:2]))
    return list(dict.fromkeys(q.strip() for q in out if q.strip()))[:4]


# ------------------------------------------------------------------ 3. ranking

def _tokens(text: str) -> set[str]:
    return {re.sub(r"(ing|es|s)$", "", w) if len(w) > 4 else w for w in re.findall(r"[a-z0-9]{3,}", text.lower())} - DULL


def relevance(item: MediaItem, need: Need) -> float:
    """How well the item's own words describe the subject of the sentence (0 to 1)."""
    title = item.title.lower()
    body = f"{item.title} {item.title} {item.description} {' '.join(item.keywords)} {item.creator or ''}".lower()
    bag = _tokens(body)
    ents = need.entities
    if ents:
        main = max(ents, key=lambda e: len(e.split()))
        et = _tokens(main)
        cov = len(et & bag) / max(len(et), 1)
        sim = 0.7 * cov + (0.2 if main.lower() in body else 0.0)
        ct = _tokens(" ".join(need.concepts))
        sim += 0.1 * (len(ct & bag) / max(len(ct), 1) if ct else 0)
    else:
        ct = _tokens(" ".join(need.concepts)) or _tokens(need.text)
        sim = len(ct & bag) / max(len(ct), 1) * 0.9
    if need.years and item.published:
        m = re.search(r"(1[0-9]{3}|20[0-9]{2})", item.published)
        if m:
            gap = abs(int(m.group(1)) - need.years[0])
            sim += 0.08 if gap <= 3 else -0.15 if gap > 40 else 0
    if item.media_type == "video" and need.media == "video":
        sim += 0.04
    return round(max(0.0, min(1.0, sim)), 3)


def score(item: MediaItem, need: Need, rel: float, auth_weight: float, rights_status: str, dup: float = 0.0) -> float:
    quality = 0.5
    if item.width and item.height:
        quality = min(1.0, (item.width * item.height) / (1280 * 720))
    media_match = 1.0 if item.media_type == need.media else 0.6
    eligible = 1.0 if rights_status == CLEAR else 0.4 if rights_status == REVIEW else 0.0
    return round(0.50 * rel + 0.15 * auth_weight + 0.10 * quality + 0.10 * media_match + 0.15 * eligible - dup, 4)


# ------------------------------------------------------------------ 4. layouts and geometry

LAYOUTS = {"SHORT": {"archival": ["cutaway", "split", "pip"], "scientific": ["split", "pip", "cutaway"],
                     "portrait": ["overlay", "pip", "split"], "place": ["cutaway", "split"],
                     "statistic": ["graphic", "overlay"], "concept": ["overlay", "pip"]},
           "DOCUMENTARY": {"archival": ["cutaway", "side_by_side", "pip"], "scientific": ["side_by_side", "cutaway", "pip"],
                           "portrait": ["side_by_side", "overlay", "pip"], "place": ["cutaway", "side_by_side"],
                           "statistic": ["graphic", "overlay"], "concept": ["overlay", "pip"]}}


def _hit(a, b) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def geometry(layout: str, size: tuple[int, int], face: tuple[float, float, float, float] | None,
             profile: str) -> dict[str, Any]:
    """Where a picture goes so that the speaker's face stays visible. face = (x, y, w, h) on the finished frame."""
    W, H = size
    fx, fy, fw, fh = face or ((0.28 * W, 0.22 * H, 0.44 * W, 0.26 * H) if profile == "SHORT" else (0.32 * W, 0.12 * H, 0.36 * W, 0.5 * H))
    keep_clear = (fx - 0.1 * fw, fy - 0.2 * fh, fw * 1.2, fh * 1.6)
    caption_zone = (0, H * 0.72, W, H * 0.28) if profile == "SHORT" else (0, H * 0.86, W, H * 0.14)
    if layout in ("cutaway", "graphic"):
        return {"layout": layout, "geometry": {"x": 0, "y": 0, "w": W, "h": H}}
    if layout == "split":
        h = H // 2
        ch = min(H, h)
        cy = int(min(max(fy + fh / 2 - 0.42 * ch, 0), H - ch))
        return {"layout": layout, "geometry": {"x": 0, "y": 0, "w": W, "h": h},
                "speaker": {"cx": 0, "cy": cy, "cw": W, "ch": ch, "x": 0, "y": h, "w": W, "h": H - h}}
    if layout == "side_by_side":
        w = W // 2
        cx = int(min(max(fx + fw / 2 - w / 2, 0), W - w))
        return {"layout": layout, "geometry": {"x": W - w, "y": 0, "w": w, "h": H},
                "speaker": {"cx": cx, "cy": 0, "cw": w, "ch": H, "x": 0, "y": 0, "w": w, "h": H}}
    scale = 0.36 if layout == "overlay" else 0.46
    w = int(W * (scale if profile == "SHORT" else scale * 0.72)) // 2 * 2
    h = int(w * (0.75 if profile == "SHORT" else 0.5625)) // 2 * 2
    m = int(W * 0.04)
    for x, y in ((m, m), (W - w - m, m), (m, int(H * 0.48)), (W - w - m, int(H * 0.48)), (m, H - h - m), (W - w - m, H - h - m)):
        box = (x, y, w, h)
        if not _hit(box, keep_clear) and not _hit(box, caption_zone):
            return {"layout": layout, "geometry": {"x": x, "y": y, "w": w, "h": h}}
    return geometry("split" if profile == "SHORT" else "side_by_side", size, face, profile)    # nowhere clear: stack


def duration_for(need: Need, layout: str, available: float | None, profile: str) -> float:
    """Longer for important or complex ideas, never past the sentence by much, never longer than the clip."""
    base = 2.4 + 2.2 * need.importance + 1.2 * need.complexity
    base = min(base, max(need.end - need.anchor + 0.8, 2.2), 6.5 if profile == "DOCUMENTARY" else 5.0)
    if layout in ("pip", "overlay"):
        base += 0.5
    if available:
        base = min(base, available)
    return round(max(base, 1.6), 2)


# ------------------------------------------------------------------ planning

@dataclass
class VisualPlan:
    needs: list[Need]
    candidates: list[dict[str, Any]] = field(default_factory=list)
    media: dict[str, Path] = field(default_factory=dict)         # timeline item id -> file
    items: list[Any] = field(default_factory=list)
    credits: list[str] = field(default_factory=list)
    provider_errors: dict[str, str] = field(default_factory=dict)
    skipped: list[dict[str, str]] = field(default_factory=list)


def make_stat_card(text: str, number: str, size: tuple[int, int], dst: Path) -> Path:
    """A clean animated-graphic base picture for a statistic (Ken Burns is applied at render time).
    Clearly generated by Mira; never presented as footage."""
    from PIL import Image, ImageDraw, ImageFont
    W, H = size
    img = Image.new("RGB", (W, H))
    px = img.load()
    for y in range(H):                      # a quiet vertical gradient
        c = int(18 + 30 * y / H)
        for x in range(0, W, 1):
            px[x, y] = (c, c + 6, c + 22)
    d = ImageDraw.Draw(img)

    def font(sz: int):
        for name in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf"):
            try:
                return ImageFont.truetype(name, sz)
            except OSError:
                continue
        return ImageFont.load_default(sz)

    big = font(int(H * 0.11 if W < H else H * 0.2))
    small = font(int(H * 0.03 if W < H else H * 0.045))
    d.text((W / 2, H * 0.42), number, font=big, fill=(255, 225, 77), anchor="mm")
    words, lines, line = text.split(), [], ""
    for w in words:
        if d.textlength(f"{line} {w}".strip(), font=small) > W * 0.8 and line:
            lines.append(line)
            line = w
        else:
            line = f"{line} {w}".strip()
    lines.append(line)
    for i, ln in enumerate(lines[:4]):
        d.text((W / 2, H * 0.55 + i * small.size * 1.5), ln, font=small, fill=(235, 235, 245), anchor="mm")
    img.save(dst)
    return dst


def plan(needs: list[Need], tl: Timeline, hub: MediaHub, folder: Path, *, face=None, max_share: float = 0.42,
         first_clear: float = 1.2, on_item: Callable[[dict], None] | None = None) -> VisualPlan:
    """Choose, download and place the pictures. Never raises for a source problem: a failing source is recorded and
    the others carry on; with nothing suitable the speaker simply stays on screen."""
    vp = VisualPlan(needs)
    profile, size, total = tl.profile, tl.size, tl.duration
    used_end, covered, last_layouts, used_prints, used_ids = 0.0, 0.0, [], [], set()
    ranked = sorted((n for n in needs if n.kind != "none" and n.importance > 0.2), key=lambda n: -n.importance)
    chosen: list[tuple[float, Any]] = []
    budget = max(1, int(total / 4.5))
    for need in ranked:
        if len(chosen) >= budget:
            break
        entry = {"sentence": need.idx, "need": need.kind}
        if need.kind == "statistic":
            chosen.append((need.anchor, (need, None, None)))
            continue
        items, errors = hub.search(need.queries, need.media, per_provider=4)
        if need.media == "video" and len(items) < 3:       # not much footage about it: photographs will do
            more, more_errors = hub.search(need.queries, "image", per_provider=3)
            items, errors = hub.dedupe(items + more), {**more_errors, **errors}
        vp.provider_errors.update(errors)
        scored = []
        for it in items:
            rel = relevance(it, need)
            if rel < 0.2:
                continue
            rights, auth = hub.verify(it)
            verdict = mv.judge(it, rights, auth, need.kind, rel)
            dup = 1.0 if (it.provider, it.item_id) in used_ids else 0.0
            scored.append((score(it, need, rel, auth.weight, rights.status, dup * 0.5), rel, it, verdict, dup))
        scored.sort(key=lambda s: -s[0])
        pick = None
        for sc, rel, it, verdict, dup in scored[:8]:
            rec = {"sentence": need.idx, "provider": it.provider, "provider_item_id": it.item_id, "title": it.title,
                   "canonical_url": it.canonical_url, "original_url": it.original_url, "creator": it.creator,
                   "published": it.published, "licence": verdict.rights.basis, "rights_status": verdict.rights.status,
                   "authenticity": verdict.authenticity.level, "provenance_confidence": verdict.provenance["provenance_confidence"],
                   "relevance": rel, "reason": verdict.reason, "metadata": {**verdict.provenance, "score": sc},
                   "retrieved_at": it.retrieved_at}
            if dup:
                rec.update(decision="DUPLICATE", reason="already used in this video")
            elif verdict.decision == "INCLUDED" and pick is None:
                pick = (need, it, verdict)
                rec["decision"] = "UNUSED"        # becomes INCLUDED once it is downloaded and placed
            else:
                rec["decision"] = {"INCLUDED": "UNUSED", "REVIEW": "REVIEW", "REJECTED": "REJECTED"}[verdict.decision]
            vp.candidates.append(rec)
        if pick:
            chosen.append((need.anchor, pick))
        else:
            vp.skipped.append({"sentence": str(need.idx), "why": "no source gave a picture that is both about this and clearly "
                                                                 "licensed" if scored else "no source returned anything relevant"})
    chosen.sort(key=lambda c: c[0])
    for _, (need, it, verdict) in chosen:
        options = list(LAYOUTS[profile].get(need.kind, ["overlay"]))
        start = max(need.anchor - 0.15, first_clear, used_end + 0.8)
        if start > min(need.end + 0.6, total - 1.5):
            vp.skipped.append({"sentence": str(need.idx), "why": "no room: too close to another picture or the end"})
            continue
        if covered > max_share * total:                      # the speaker has been hidden enough: small pictures only
            options = [l for l in options if l in ("overlay", "pip", "graphic")] or ["overlay", "pip"]
        g, layout = None, ""
        for cand in options + ["overlay", "pip", "split" if profile == "SHORT" else "side_by_side"]:
            trial = geometry(cand, size, face, profile)       # may turn into another layout if nothing is clear
            if last_layouts[-2:] != [trial["layout"]] * 2:    # never the same look three times running
                g, layout = trial, trial["layout"]
                break
        g = g or geometry(options[0], size, face, profile)
        layout = g["layout"]
        path = None
        meta: dict[str, Any] = {}
        if it is None:                                       # a statistic: a generated graphic, labelled as such
            number = (need.numbers[0] if need.numbers else "").strip() or (re.findall(r"\d[\d,\.]*\s?\S*", need.text) or ["•"])[0]
            folder.mkdir(parents=True, exist_ok=True)
            path = make_stat_card(need.text, number, size, folder / f"stat_{need.idx}.png")
            prov = {"provider": "mira", "provider_item_id": f"stat-{need.idx}", "canonical_url": "mira:generated-graphic",
                    "publisher": "Mira", "creator": "Mira (generated)", "authenticity": "GENERATED", "rights_basis": "OWN",
                    "provenance_confidence": 1.0, "description": need.text[:200], "retrieved_at": now()}
            lic = {"status": "GENERATED", "basis": "OWN", "credit": "Illustrative graphic made by Mira"}
            media_kind, label, avail = "image", "ILLUSTRATIVE GRAPHIC", None
            rec = {"sentence": need.idx, "provider": "mira", "provider_item_id": f"stat-{need.idx}", "title": need.text[:120],
                   "canonical_url": "mira:generated-graphic", "licence": "OWN", "rights_status": "CLEAR", "authenticity": "GENERATED",
                   "provenance_confidence": 1.0, "relevance": 1.0, "decision": "INCLUDED", "reason": "graphic generated from the spoken statistic",
                   "metadata": prov}
        else:
            try:
                path = hub.download(it, folder)
            except Exception as exc:
                vp.skipped.append({"sentence": str(need.idx), "why": f"download failed from {it.provider}: {str(exc)[:80]}"})
                continue
            media_kind = it.media_type
            fp = mv.fingerprint(path, media_kind)
            if fp is not None and any(mv.distance(fp, u) <= 5 for u in used_prints):
                vp.skipped.append({"sentence": str(need.idx), "why": "looks the same as a picture already used"})
                continue
            if fp is not None:
                used_prints.append(fp)
            avail = None
            if media_kind == "video":
                from .agents.agent5_video_production import probe
                try:
                    avail = probe(path)["duration"]
                except Exception:
                    vp.skipped.append({"sentence": str(need.idx), "why": "downloaded clip could not be read"})
                    continue
            prov, lic = verdict.provenance, {"status": "CLEAR", "basis": verdict.rights.basis, "conditions": verdict.rights.conditions,
                                              "credit": mv.credit_line(it, verdict.rights), "evidence": verdict.rights.evidence}
            label = "ARCHIVAL " + ("FOOTAGE" if media_kind == "video" else "PHOTO") if verdict.label == "ARCHIVAL" else "ILLUSTRATIVE IMAGE"
            rec = next((c for c in vp.candidates if c["provider"] == it.provider and c["provider_item_id"] == it.item_id and c["sentence"] == need.idx), None)
            used_ids.add((it.provider, it.item_id))
        dur = duration_for(need, layout, avail, profile)
        end = min(start + dur, total - 0.3)
        if end - start < 1.4:
            vp.skipped.append({"sentence": str(need.idx), "why": "too short to show"})
            continue
        op = layout
        item = tl.add("V1", op, start, end, source_asset_id=None, src_start=0.0, src_end=end - start,
                      params={**g, "media_kind": media_kind, "available": avail, "label": label, "sentence": need.idx,
                              "words": need.text[:120], "file": str(path), "queries": need.queries},
                      confidence=round(rec["relevance"] if rec else 1.0, 2), provenance=prov, license=lic)
        vp.media[item.id] = path
        vp.credits.append(f"{start:5.1f}-{end:5.1f}s  {label}: {item.provenance.get('publisher') or ''} | {lic.get('credit', '')} | "
                          f"{prov.get('canonical_url')}")
        if rec:
            rec["decision"], rec["asset_path"] = "INCLUDED", str(path)
            if rec not in vp.candidates:
                vp.candidates.append(rec)
        used_end, covered = end, covered + (end - start if layout in ("cutaway", "graphic", "split", "side_by_side") else 0)
        last_layouts.append(layout)
        vp.items.append(item)
        if on_item:
            on_item(rec or {})
    return vp
