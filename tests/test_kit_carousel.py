"""The main account's kit carousels (mira/kit_carousel.py): the account stop, topics, facts, the fix loop and the switch."""

from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mira import cloud, kit_carousel as kit, lessons
from mira.llm import Gemini

DAY = dt.date(2026, 12, 29)
SAMPLE = json.loads((kit.KIT / "samples" / "03-upi-pin-rule.json").read_text(encoding="utf-8"))
FACTS = [{"fact": f"Fact {i} about UPI. Call 1930.", "sources": {"https://www.npci.org.in/upi": "npci.org.in"}} for i in range(5)]
KNOWN = {"facts": FACTS, "text": "\n".join(f["fact"] for f in FACTS), "unsure": []}
TOPIC = {"topic": "Why your UPI PIN is only for paying", "group": "online safety", "surprise": "You never need it to get money", "check": []}
BACKUP = {"topic": "What a QR code really holds", "group": "tech you use daily", "surprise": "Often just a line of text", "check": []}


class Gateway:
    """Answers by prompt; `replies` maps a prompt id to a list of answers, the last one repeats."""

    def __init__(self, **replies: list[Any]):
        self.replies = {k.replace("_", "."): list(v) for k, v in replies.items()}
        self.asked: list[tuple[str, dict[str, Any]]] = []

    def run(self, prompt: Any, *, validate: Any = lambda x: x, temperature: float = 0.4, **values: Any) -> Any:
        self.asked.append((prompt.prompt_id, copy.deepcopy(values)))
        rows = self.replies[prompt.prompt_id]
        return validate(copy.deepcopy(rows.pop(0) if len(rows) > 1 else rows[0]))

    def turns(self) -> list[list[tuple[str, str]]]:
        return [v["turns"] for k, v in self.asked if k == "kit.write"]


def world(gateway: Any, tmp_path: Path | None = None, **cloud_cfg: Any) -> Any:
    settings = SimpleNamespace(profile={"cloud": cloud_cfg}, data_dir=tmp_path)
    return SimpleNamespace(gateway=gateway, env={"IG_USER_ID": "1", "IG_USER_ID_2": "2"}, fetch=None, search=None, settings=settings)


def drawable(monkeypatch: pytest.MonkeyPatch, *results: str) -> None:
    """Stand in for the slide maker: each call gives the next result, then always "" (good)."""
    left = list(results)
    monkeypatch.setattr(kit, "render", lambda data, out: (left.pop(0) if left else "", []))


GOOD = {"kit_truth": [{"problems": []}], "kit_editor": [{"problems": []}],
        "kit_caption": [{"caption": "You never need your PIN to get money.", "linkedin": "Your PIN only pays.", "hashtags": ["#UPI", "#Soulnity"]}],
        "soulnity_check": [{"checks": [{"n": 1, "ok": True}, {"n": 2, "ok": True}]}]}


# ------------------------------------------------------------------ the account

def test_only_the_main_account_may_use_the_kit() -> None:
    kit.only_main("main", {"IG_USER_ID": "1", "IG_USER_ID_2": "2"})
    kit.only_main("main", {})                                       # a dry run has no account keys
    with pytest.raises(kit.KitError):
        kit.only_main("soulnity", {})
    with pytest.raises(kit.KitError):
        kit.only_main("main", {"IG_USER_ID": "2", "IG_USER_ID_2": "2"})
    o = world(Gateway())
    with pytest.raises(kit.KitError):
        kit.make_post(o, "soulnity", DAY, [], find=lambda kind: pytest.fail("looked for topics"))
    assert o.gateway.asked == []


# ------------------------------------------------------------------ the topic

def test_topics_follow_the_kits_rules_in_code() -> None:
    raw = {**TOPIC, "backups": [BACKUP, {"topic": "The history of UPI", "group": "tech you use daily", "surprise": "x"}]}
    posted = [{"title": "Some post", "group": "online safety"}, {"title": "Another", "group": "reading numbers"}]
    assert [t["topic"] for t in kit.choose(world(Gateway(kit_topic=[raw])), [], posted)] == [BACKUP["topic"]]
    with pytest.raises(kit.KitError):                               # too close to a past post, and nothing else left
        kit.choose(world(Gateway(kit_topic=[TOPIC])), [], [{"title": TOPIC["topic"], "group": ""}])


def test_books_and_history_are_set_aside_for_soulnity() -> None:
    rows = [{"title": "How AI picks words", "by": "A", "url": "https://a.com/x"}, {"title": "A book on Stoic calm", "by": "B", "url": "https://b.com/x"}]
    mine, theirs = kit.research_today(DAY, lambda kind: rows)
    assert {p["by"] for p in mine} == {"A"} and {p["by"] for p in theirs} == {"B"}


# ------------------------------------------------------------------ the facts

@pytest.mark.parametrize("url,ok", [
    ("https://www.nist.gov/passwords", True), ("http://www.nist.gov/passwords", False), ("https://127.0.0.1/admin", False),
    ("https://localhost/admin", False), ("https://intranet.local/page", False), ("https://a.com:8080/page", False),
    ("https://me:pw@a.com/page", False), ("https://openai.com/", False), (None, False)])
def test_only_public_pages_are_opened(url: Any, ok: bool) -> None:
    assert kit._public(url) is ok


def test_library_is_public_and_counts_as_official() -> None:
    urls = [u for _, u in kit.library()]
    assert len(urls) == len(set(urls)) and all(kit._public(u) and kit.official(u) for u in urls)
    assert kit.official("https://cybercrime.gov.in/help") and not kit.official("https://notgov.in.example.com/x")


def test_a_fact_needs_an_official_page_or_agent_3s_yes() -> None:
    sources = [{"source_id": "s1", "url": "https://www.nist.gov/a", "publisher": "nist.gov", "band": "MODERATE", "flags": []},
               {"source_id": "s2", "url": "https://blog.example.com/a", "publisher": "example.com", "band": "MODERATE", "flags": []},
               {"source_id": "s3", "url": "https://www.nist.gov/b", "publisher": "nist.gov", "band": "LOW", "flags": ["POSSIBLE_PROMPT_INJECTION"]}]

    def claim(cid: str, status: str, why: str = "", kind: str = "FACT") -> dict[str, str]:
        return {"claim_id": cid, "statement": cid, "status": status, "claim_type": kind, "explanation": why}
    claims = [claim("official", "UNVERIFIED"), claim("one blog", "PARTIALLY_VERIFIED"), claim("two blogs", "VERIFIED"), claim("disputed", "DISPUTED"),
              claim("wrong number", "UNVERIFIED", "The figure does not match the figure"), claim("opinion", "VERIFIED", kind="OPINION"), claim("tricked", "UNVERIFIED")]
    backing = {"one blog": "s2", "two blogs": "s2", "tricked": "s3"}
    content = json.dumps({"evidence_and_citations": sources, "key_facts_and_claims": claims})
    db = SimpleNamespace(get=lambda *a: {"content_json": content}, all=lambda q, a: [{"source_id": backing.get(a[0], "s1")}])
    assert [f["fact"] for f in kit.confirmed(SimpleNamespace(db=db), "v")] == ["official", "two blogs"]


def test_the_useful_part_of_a_long_page_is_kept() -> None:
    page = "Nothing to see in this long opening sentence about our company. " * 200 + "Your UPI PIN is only for paying, never for receiving money. " * 3
    assert "never for receiving" in kit.focus(page, kit.a1.tokens("UPI PIN receiving money"))


# ------------------------------------------------------------------ words and slides

def test_problems_go_back_in_the_same_chat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    drawable(monkeypatch, "slide 2: the text does not fit, make it shorter")
    o = world(Gateway(kit_write=[SAMPLE], **GOOD))
    data, wrong = kit.write(o, TOPIC, KNOWN, [], tmp_path)
    first, second = o.gateway.turns()
    assert [r for r, _ in second] == ["user", "model", "user"] and second[0] == first[0]
    assert "slide 2: the text does not fit" in second[2][1] and "full corrected JSON" in second[2][1]
    assert data["name"] == "Khushal Sinhmar" and data["theme"] == "paper" and len(wrong) == 1


def test_a_false_line_is_sent_back_and_never_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    drawable(monkeypatch)
    lie = {"problems": [{"slide": 2, "text": "UPI is always free", "why": "not said"}]}
    o = world(Gateway(kit_write=[SAMPLE], **{**GOOD, "kit_truth": [lie]}))
    with pytest.raises(kit.NextTopic, match="always free"):
        kit.write(o, TOPIC, KNOWN, [], tmp_path)
    assert len(o.gateway.turns()) == 1 + kit.FIXES


def test_thin_facts_mean_a_backup_topic(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    drawable(monkeypatch)
    with pytest.raises(kit.NextTopic, match="too thin"):
        kit.write(world(Gateway(kit_write=[{"error": "no numbers"}], **GOOD)), TOPIC, KNOWN, [], tmp_path)


def test_style_rules_the_kit_leaves_to_the_model() -> None:
    assert kit.style_problems(SAMPLE) == []
    bad = copy.deepcopy(SAMPLE)
    bad["slides"][3]["art"] = "unicorn"
    bad["slides"][1]["body"] = "The model samples tokens — always."
    said = " ".join(kit.style_problems(bad))
    assert "no drawing called 'unicorn'" in said and "'tokens'" in said and "em dashes" in said


def test_a_number_that_is_not_in_the_facts_is_caught() -> None:
    o = world(Gateway(**GOOD))
    assert kit.untrue(o, SAMPLE, KNOWN["text"]) == []
    assert any("number" in p for p in kit.untrue(o, SAMPLE, "Only facts without any figure."))


def test_a_broken_slide_maker_is_not_blamed_on_the_model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def run(*a: Any, **kw: Any) -> Any:
        assert "GEMINI_API_KEY" not in kw["env"]
        return SimpleNamespace(returncode=1, stdout="", stderr="Traceback (most recent call last):\nModuleNotFoundError: No module named 'jinja2'")
    monkeypatch.setenv("GEMINI_API_KEY", "secret")
    monkeypatch.setattr(kit.subprocess, "run", run)
    with pytest.raises(kit.KitError, match="jinja2"):
        kit.render(SAMPLE, tmp_path / "x")


def test_real_slides_come_out_as_jpg_and_pdf(tmp_path: Path) -> None:
    from PIL import Image
    try:
        files = kit.draw({"carousel": SAMPLE, "title": "UPI"}, tmp_path / "out")
    except kit.KitError as exc:
        if "playwright" in str(exc).lower() or "Executable" in str(exc):
            pytest.skip("Chromium for Playwright isn't installed here")
        raise
    assert [f.name for f in files] == [f"{i:02d}.jpg" for i in range(1, 7)] and (tmp_path / "out" / "post.pdf").is_file()
    with Image.open(files[0]) as im:
        assert im.size == (1080, 1350) and im.format == "JPEG"


# ------------------------------------------------------------------ all of it, and the daily post

def test_a_backup_topic_takes_over(monkeypatch: pytest.MonkeyPatch) -> None:
    drawable(monkeypatch)

    def research(o: Any, topic: dict[str, Any], hints: list[str]) -> dict[str, Any]:
        if topic["topic"] == TOPIC["topic"]:
            raise kit.NextTopic("the surprise could not be confirmed")
        return KNOWN
    monkeypatch.setattr(kit, "research", research)
    o = world(Gateway(kit_topic=[{**TOPIC, "backups": [BACKUP]}], kit_write=[SAMPLE], **GOOD))
    post = kit.make_post(o, "main", DAY, [], find=lambda kind: [])
    assert post["topic"] == BACKUP["topic"] and "could not be confirmed" in post["fell_back"]
    assert post["title"] == "Getting money never needs your UPI PIN." and post["hashtags"] == ["#UPI"]
    assert "Facts checked with: NPCI" in post["instagram_text"] and "Soulnity" not in post["instagram_text"]


def test_the_switch_is_off_until_you_say_yes_and_never_reaches_soulnity() -> None:
    settings = json.loads((Path(__file__).parent.parent / "mira.settings.json").read_text(encoding="utf-8"))
    assert settings["cloud"]["main_carousel"] in ("lessons", "kit")
    assert not cloud.kit_on(world(None, main_carousel="lessons"), "main") and not cloud.kit_on(world(None), "main")
    assert cloud.kit_on(world(None, main_carousel="kit"), "main") and not cloud.kit_on(world(None, main_carousel="kit"), "soulnity")


def test_daily_post_gives_the_kit_only_main_history(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[Any] = []
    idea = {"title": "A book on calm", "by": "B", "url": "https://b.com/x"}

    def make_post(o: Any, auto: str, day: dt.date, posted: list[dict[str, str]]) -> dict[str, Any]:
        seen.append(posted)
        return {"maker": "kit", "topic": "New", "for_soulnity": [idea]}
    monkeypatch.setattr(kit, "make_post", make_post)
    (tmp_path / "soulnity.json").write_text(json.dumps({"history": [{"topic": "Meditations", "date": "2026-12-27"}]}), encoding="utf-8")
    state = {"history": [{"topic": "Old", "date": "2026-12-26"}, {"topic": "Newer", "group": "online safety", "date": "2026-12-27"}], "day": {}}
    o = world(None, tmp_path, main_carousel="kit")
    call = lambda *a, **k: json.dumps({"data": []}).encode()  # noqa: E731
    o.env["IG_ACCESS_TOKEN"] = "t"
    cloud.write(o, "main", state, DAY, call, state_dir=tmp_path)            # a dry run writes no record
    assert not (tmp_path / cloud.IDEAS_FOR_SOULNITY).exists()
    post = cloud.write(o, "main", state, DAY, call)
    assert seen[0] == [{"title": "Newer", "group": "online safety"}, {"title": "Old", "group": ""}]
    assert "for_soulnity" not in post and "A book on calm" in (tmp_path / cloud.IDEAS_FOR_SOULNITY).read_text(encoding="utf-8")


def test_a_kit_post_is_never_sent_to_soulnity(tmp_path: Path) -> None:
    now = dt.datetime(2026, 12, 29, 9, tzinfo=cloud.IST)
    post = {"maker": "kit", "topic": "T", "group": "online safety", "title": "T", "pages": 1, "type": "kit", "url": "", "source_title": "T",
            "kind": "article", "category": "x", "instagram_text": "T", "linkedin_text": "T"}
    day = {"date": "2026-12-29", "places": {"instagram": {"status": "sending", "tries": 1}}, "post": post}
    cloud.save(tmp_path, {"history": [], "day": day}, "soulnity")
    with pytest.raises(cloud.CloudError, match="never for Soulnity"):
        cloud.send(world(None, tmp_path), "soulnity", now, publish=lambda *a, **k: pytest.fail("posted"))
    state = {"history": [], "day": {**day, "places": {"instagram": {"status": "posted", "link": "l"}}}}
    cloud._remember(state, "main")
    assert state["history"][0]["group"] == "online safety"


def test_gemini_gets_the_whole_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[Any] = []

    def request(url: str, **kw: Any) -> bytes:
        sent.append(kw["json_body"]["contents"])
        return json.dumps({"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}).encode()
    monkeypatch.setattr("mira.llm.request", request)
    model = Gemini("k", "gemini-x")
    model.generate_json([("user", "a"), ("model", "b"), ("user", "c")])
    model.generate_json("plain")
    assert [(c["role"], c["parts"][0]["text"]) for c in sent[0]] == [("user", "a"), ("model", "b"), ("user", "c")]
    assert sent[1] == [{"role": "user", "parts": [{"text": "plain"}]}]


def test_kit_sources_are_feeds_mira_already_has() -> None:
    assert set(kit.KINDS) <= set(lessons.TYPES)
