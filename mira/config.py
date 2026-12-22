"""Settings: secrets come only from environment variables; choices come from mira.settings.json."""

from __future__ import annotations

import copy
import json
import re
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(RuntimeError):
    """A required setting is missing or invalid."""


SOURCES = ("google_news", "official_blogs", "india_tech", "hackernews", "producthunt", "arxiv", "gdelt", "youtube", "reddit",
           "substack", "instagram")
MAX_HASHTAGS = 30          # Meta allows 30 different hashtags a week per account
MAX_NEWSLETTERS = 50


def substack_name(entry: str) -> str:
    """A Substack newsletter's name from "name", "name.substack.com" or its address. Raises ConfigError."""
    text = str(entry).strip().lower()
    text = re.sub(r"^https?://", "", text).split("/", 1)[0]
    text = text[:-len(".substack.com")] if text.endswith(".substack.com") else text
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", text):
        raise ConfigError(f"'{str(entry)[:60]}' isn't a Substack newsletter. Use its name, like 'oneusefulthing', "
                          "or its address, like oneusefulthing.substack.com.")
    return text
RETIRED_SOURCES = {"openalex", "crossref"}     # old settings files may still list them: ignored
RESEARCH_MODES = ("default", "apify")
APIFY_FREE_MONTHLY_USD = 4.5    # stay under Apify's free monthly credit, with room to spare
PLATFORMS = ("instagram", "youtube")

DEFAULT_PROFILE: dict[str, Any] = {
    "niche": "AI: new tools and launches, big AI news, and practical AI how-tos people can use",
    "region": "IN",
    "language": "en",
    "timezone": "Asia/Kolkata",
    "topics_per_day": 5,
    "script_format": "SHORT",            # SHORT (reel) or DOCUMENTARY (long YouTube video)
    "script_language": "EN",             # EN or HI
    "reel_seconds": 45,
    "youtube_seconds": 480,
    "video_style": "black",            # black, visual (photos on top, you below) or motion (animated graphics)
    # Faceless videos (no recording): the free voice (empty: an Indian English or Hindi voice that fits the script),
    # how fast it reads, how loud your own music from data/music is, and remotion, ffmpeg or auto (best available).
    "faceless": {"voice": "", "rate": "+0%", "music_volume": 0.12, "renderer": "auto"},
    "script_style": "friendly, clear and simple",
    "default_hashtags": [],
    "youtube_privacy": "private",
    "platforms": ["instagram"],          # add "youtube" once the channel and its secrets exist
    "accounts": {"instagram": "personal AI account", "youtube": "main channel"},
    "publish_mode": "api",               # api: Mira posts after your yes; manual: Mira gives you a folder to upload
    "sources": list(SOURCES),
    "substack": [],                      # Substack newsletter names; read from name.substack.com/feed
    # Instagram hashtags searched through the Graph API (needs the Public Content Access feature)
    "instagram_hashtags": ["artificialintelligence", "aitools", "chatgpt", "futureofwork", "productivitytips"],
    # What Google News is asked for: one search per line.
    "search_queries": [
        '"AI tool" (launch OR launches OR launched OR "new feature")',
        '(OpenAI OR Anthropic OR "Google Gemini" OR "Meta AI" OR "Microsoft Copilot") AI',
        '"how to use" (ChatGPT OR Gemini OR Claude OR Copilot OR "AI tools")',
    ],
    "gdelt_query": '(ChatGPT OR OpenAI OR Anthropic OR "artificial intelligence") sourcelang:english',
    "hackernews_queries": ["AI", "LLM"],
    # A story is kept only if its headline has one of these words (or its summary has two).
    # Posts from the AI companies' own feeds are always kept.
    "ai_terms": ["AI", "artificial intelligence", "genai", "LLM", "LLMs", "language model", "language models",
                 "ChatGPT", "GPT", "OpenAI", "Anthropic", "Claude", "Gemini", "DeepMind", "Copilot", "Llama",
                 "Mistral", "DeepSeek", "chatbot", "chatbots", "machine learning", "deep learning", "agentic"],
    "feeds": {
        "official_blogs": ["https://openai.com/news/rss.xml", "https://blog.google/technology/ai/rss/",
                           "https://deepmind.google/blog/rss.xml", "https://about.fb.com/news/tag/ai/feed/",
                           "https://engineering.fb.com/category/ai-research/feed/",
                           "https://news.microsoft.com/source/topics/ai/feed/", "https://huggingface.co/blog/feed.xml"],
        "india_tech": ["https://indianexpress.com/section/technology/artificial-intelligence/feed/",
                       "https://economictimes.indiatimes.com/tech/artificial-intelligence/rssfeeds/119215726.cms",
                       "https://analyticsindiamag.com/feed/", "https://inc42.com/feed/",
                       "https://www.medianama.com/feed/", "https://yourstory.com/feed"],
        "producthunt": ["https://www.producthunt.com/feed?category=artificial-intelligence"],
    },
    # default: free sources, Apify only as a backup for Reddit/YouTube. apify: Reddit/YouTube through Apify.
    "research_mode": "default",
    "apify": {"max_items": 8, "max_usd_per_run": 0.04},
    "approval_hours": {"G1": 72, "G5": 24},
    # Free-tier call limits per day. The money ceiling is always 0: Mira never spends.
    # Per day. Gemini counts calls; each news source counts discovery runs.
    "daily_limits": {"gemini": 50, "google_news": 10, "official_blogs": 10, "india_tech": 10, "hackernews": 10,
                     "producthunt": 10, "arxiv": 10, "gdelt": 10, "youtube": 20,
                     "reddit": 10, "substack": 10, "instagram": 5, "apify": 3},
}


def _load_dotenv(path: Path) -> None:
    """Load KEY=VALUE lines from a local .env file without overriding real env vars."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _positive_int(profile: dict[str, Any], key: str) -> None:
    value = profile[key]
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ConfigError(f"{key} must be a positive whole number.")


def save_search_settings(path: Path, changes: dict[str, Any]) -> dict[str, Any]:
    """Change only the search words and sources in the settings file; refuse anything load_profile rejects."""
    current = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    for key in ("search_queries", "ai_terms", "sources", "substack", "instagram_hashtags"):
        if key in changes:
            if not isinstance(changes[key], list):
                raise ConfigError(f"{key} must be a list.")
            current[key] = changes[key]
    if not current.get("sources", True):
        raise ConfigError("Turn on at least one source.")
    trial = path.with_name(path.name + ".new")
    trial.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        profile = load_profile(trial)
        trial.replace(path)
    finally:
        trial.unlink(missing_ok=True)
    return profile


def load_profile(path: Path) -> dict[str, Any]:
    profile = copy.deepcopy(DEFAULT_PROFILE)
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{path.name} is not valid JSON: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ConfigError(f"{path.name} must hold one JSON object.")
        for key, value in loaded.items():          # nested dicts merge, so you only list what you change
            if isinstance(value, dict) and isinstance(profile.get(key), dict):
                profile[key] = {**profile[key], **value}
            else:
                profile[key] = value

    if not isinstance(profile.get("substack"), list):
        raise ConfigError("substack must be a list of newsletter names.")
    names = list(dict.fromkeys(substack_name(n) for n in profile["substack"] if str(n).strip()))
    if len(names) > MAX_NEWSLETTERS:
        raise ConfigError(f"Keep it to {MAX_NEWSLETTERS} Substack newsletters or fewer.")
    profile["substack"] = names
    tags = profile.get("instagram_hashtags")
    if not isinstance(tags, list):
        raise ConfigError("instagram_hashtags must be a list.")
    clean = list(dict.fromkeys(str(t).strip().lstrip("#").lower() for t in tags if str(t).strip()))
    for t in clean:
        if not re.fullmatch(r"[a-z0-9_]{1,60}", t):
            raise ConfigError(f"'#{t[:40]}' isn't a hashtag Instagram can search: letters, numbers and _ only.")
    if len(clean) > MAX_HASHTAGS:
        raise ConfigError(f"Keep it to {MAX_HASHTAGS} hashtags or fewer: Instagram allows 30 different ones a week.")
    profile["instagram_hashtags"] = clean
    region = str(profile["region"]).upper()
    if len(region) != 2 or not region.isalpha():
        raise ConfigError("region must be a 2-letter country code, like IN.")
    profile["region"] = region
    if profile["language"] not in ("en", "hi"):
        raise ConfigError("language must be 'en' or 'hi'.")
    profile["script_format"] = str(profile["script_format"]).upper()
    if profile["script_format"] not in ("SHORT", "DOCUMENTARY"):
        raise ConfigError("script_format must be SHORT or DOCUMENTARY.")
    profile["script_language"] = str(profile["script_language"]).upper()
    if profile["script_language"] not in ("EN", "HI"):
        raise ConfigError("script_language must be EN or HI.")
    if profile["youtube_privacy"] not in ("private", "unlisted", "public"):
        raise ConfigError("youtube_privacy must be private, unlisted or public.")
    if profile["publish_mode"] not in ("api", "manual"):
        raise ConfigError("publish_mode must be 'api' or 'manual'.")
    profile["platforms"] = [str(p).lower() for p in profile["platforms"]]
    bad = set(profile["platforms"]) - set(PLATFORMS)
    if bad:
        raise ConfigError(f"Unknown platforms: {sorted(bad)}. Mira supports instagram and youtube.")
    if not profile["platforms"]:
        raise ConfigError("platforms needs at least one platform, like [\"instagram\"].")
    profile["sources"] = [s for s in profile["sources"] if s not in RETIRED_SOURCES]
    bad = set(profile["sources"]) - set(SOURCES)
    if bad:
        raise ConfigError(f"Unknown sources: {sorted(bad)}. Choose from {', '.join(SOURCES)}.")
    for key in ("search_queries", "hackernews_queries", "ai_terms"):
        value = profile[key]
        if not isinstance(value, list) or not value or len(value) > 60 or not all(
                isinstance(v, str) and v.strip() and len(v) <= 300 for v in value):
            raise ConfigError(f"{key} must be a list of 1 to 60 short texts.")
    if not isinstance(profile["gdelt_query"], str) or not profile["gdelt_query"].strip():
        raise ConfigError("gdelt_query must be a search text.")
    feeds = profile["feeds"]
    if not isinstance(feeds, dict) or not all(
            isinstance(urls, list) and all(isinstance(u, str) and u.startswith("https://") for u in urls)
            for urls in feeds.values()):
        raise ConfigError("feeds must map a source name to a list of https:// addresses.")
    if not isinstance(profile["default_hashtags"], list):
        raise ConfigError("default_hashtags must be a list, like [\"AI\", \"tech\"].")
    for key in ("reel_seconds", "youtube_seconds", "topics_per_day"):
        _positive_int(profile, key)
    if profile["video_style"] not in ("black", "visual", "motion", "cinema", "mix"):
        raise ConfigError("video_style must be \"black\", \"visual\", \"motion\", \"cinema\" or \"mix\".")
    fl = profile["faceless"]
    if not isinstance(fl, dict) or set(fl) - {"voice", "rate", "music_volume", "renderer"}:
        raise ConfigError("faceless takes voice, rate, music_volume and renderer.")
    if not re.fullmatch(r"[A-Za-z]{2,3}-[A-Za-z]{2,4}-[A-Za-z]+Neural|", str(fl["voice"])):
        raise ConfigError("faceless voice must be an Edge voice name like en-IN-PrabhatNeural, or empty.")
    if not re.fullmatch(r"[+-]\d{1,2}%", str(fl["rate"])):
        raise ConfigError("faceless rate must look like +0%, +10% or -5%.")
    if not isinstance(fl["music_volume"], (int, float)) or not 0 <= fl["music_volume"] <= 0.5:
        raise ConfigError("faceless music_volume must be between 0 and 0.5.")
    if fl["renderer"] not in ("auto", "remotion", "ffmpeg"):
        raise ConfigError("faceless renderer must be auto, remotion or ffmpeg.")
    for gate, hours in profile["approval_hours"].items():
        if gate not in ("G1", "G5") or not isinstance(hours, (int, float)) or hours <= 0:
            raise ConfigError("approval_hours takes G1 and G5 with a positive number of hours.")
    profile["research_mode"] = str(profile["research_mode"]).lower()
    if profile["research_mode"] not in RESEARCH_MODES:
        raise ConfigError("research_mode must be 'default' or 'apify'.")
    ap = profile["apify"]
    items, usd = ap.get("max_items"), ap.get("max_usd_per_run")
    if not isinstance(items, int) or isinstance(items, bool) or not 1 <= items <= 25:
        raise ConfigError("apify.max_items must be a whole number from 1 to 25.")
    if not isinstance(usd, (int, float)) or isinstance(usd, bool) or not 0 < usd <= 0.1:
        raise ConfigError("apify.max_usd_per_run must be more than 0 and at most 0.1 (US dollars).")
    for name, limit in profile["daily_limits"].items():
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
            raise ConfigError(f"daily_limits.{name} must be a whole number of calls (0 or more).")
    worst_month = profile["daily_limits"].get("apify", 0) * usd * 31
    if worst_month > APIFY_FREE_MONTHLY_USD:
        raise ConfigError(f"Apify settings could spend up to ${worst_month:.2f} a month (daily_limits.apify x "
                          f"apify.max_usd_per_run x 31), more than the ${APIFY_FREE_MONTHLY_USD} kept inside "
                          "Apify's free credit. Lower one of them.")
    return profile


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str | None
    gemini_model: str
    youtube_api_key: str | None
    data_dir: Path
    output_dir: Path
    profile: dict[str, Any] = field(default_factory=dict)
    gemini_fallback_model: str = "gemini-3.1-flash-lite"    # used when the main model is busy

    pixabay_api_key: str | None = None                      # free photos for the "With visuals" videos
    pexels_api_key: str | None = None                       # free stock clips for faceless videos (optional)
    smart_edit: bool = True                                 # Agent 5's intelligent editor (MIRA_SMART_EDIT=0 turns it off)
    enhance_audio: bool = True                              # clean the voice into a separate file (MIRA_ENHANCE_AUDIO=0 turns it off)
    background_mode: str = "original"                       # original | blur | subtle_blur | gradient | studio (MIRA_BACKGROUND)
    visuals: bool = False                                   # add archival/illustrative visuals from free official sources (MIRA_VISUALS=1)
    edit_level: str = "balanced"                            # conservative | balanced | aggressive (MIRA_EDIT_LEVEL)
    nasa_api_key: str | None = None                         # optional free keys: more requests per hour from these sources
    smithsonian_api_key: str | None = None
    europeana_api_key: str | None = None

    @property
    def niche(self) -> str: return self.profile["niche"]
    @property
    def region(self) -> str: return self.profile["region"]
    @property
    def language(self) -> str: return self.profile["language"]

    def require_gemini(self) -> str:
        if not self.gemini_api_key:
            raise ConfigError("GEMINI_API_KEY is not set. Add it to .env locally or to GitHub Secrets.")
        return self.gemini_api_key


def load_settings(root: Path | None = None) -> Settings:
    root = (root or Path.cwd()).resolve()
    _load_dotenv(root / ".env")

    def opt(name: str) -> str | None:
        value = os.environ.get(name, "").strip()
        return value or None

    data_dir = Path(opt("MIRA_DATA_DIR") or root / "data")
    output_dir = Path(opt("MIRA_OUTPUT_DIR") or root / "output")
    data_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    return Settings(
        gemini_api_key=opt("GEMINI_API_KEY"),
        gemini_model=opt("MIRA_GEMINI_MODEL") or "gemini-3.5-flash-lite",
        gemini_fallback_model=opt("MIRA_GEMINI_FALLBACK_MODEL") or "gemini-3.1-flash-lite",
        youtube_api_key=opt("YOUTUBE_API_KEY"),
        pixabay_api_key=opt("PIXABAY_API_KEY"),
        pexels_api_key=opt("PEXELS_API_KEY"),
        smart_edit=(opt("MIRA_SMART_EDIT") or "1").lower() not in ("0", "false", "no", "off"),
        edit_level=(opt("MIRA_EDIT_LEVEL") or "balanced").lower(),
        enhance_audio=(opt("MIRA_ENHANCE_AUDIO") or "1").lower() not in ("0", "false", "no", "off"),
        background_mode=(opt("MIRA_BACKGROUND") or "original").lower(),
        visuals=(opt("MIRA_VISUALS") or "0").lower() in ("1", "true", "yes", "on"),
        nasa_api_key=opt("NASA_API_KEY"),
        smithsonian_api_key=opt("SMITHSONIAN_API_KEY"),
        europeana_api_key=opt("EUROPEANA_API_KEY"),
        data_dir=data_dir,
        output_dir=output_dir,
        profile=load_profile(root / "mira.settings.json"),
    )
